"""Claude-powered FinOps analyst that investigates cost hikes via tool calls."""
import json

import anthropic

from . import adf_costs, analytics, config

SYSTEM = """You are a FinOps cost analyst for an Azure estate. Costs are daily, available in the billing
currency (currency="local", the default) and in USD (currency="usd"); use the one the user asks for
and always name the currency/symbol in your answer. Costs are tagged with business vertical and tenant, and broken down by subscription, service,
resource group and meter category.

When asked about cost hikes:
1. Call get_cost_hikes at the level the user asked about (e.g. group_by [vertical, service]).
2. Drill into the biggest hikes (filter by that vertical/tenant/subscription and group by a finer
   dimension such as resource_group or meter_category) to find what actually drove the change.
3. Report concisely: what rose, by how much (amount and %), against which baseline (day-over-day,
   week-over-week, 7d vs prior 7d), and the likely driver. Lead with the largest $ impact.
Never invent numbers; only quote tool results. 'Unassigned' means the resource lacks the vertical or
tenant tag - call that out as a tagging gap when material. If data is missing, say so."""

CUR = {"type": "string", "enum": ["local", "usd"],
       "description": "'local' = billing currency (default), 'usd' = US dollars. Thresholds/amounts are in this currency."}

TOOLS = [
    {
        "name": "get_cost_hikes",
        "description": "Detect cost hikes grouped by dimensions. Compares latest day vs previous day, "
                       "vs same weekday last week, and last 7d vs prior 7d.",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "array", "items": {"type": "string"}, "description": "Dimensions: " + ", ".join(analytics.DIMENSIONS) + ", or any tag as 'tag:<key>' (see list_dimensions). e.g. ['vertical','service']"},
                "filters": {"type": "object", "description": "Equality filters, e.g. {\"vertical\":\"Retail\"}. "
                            "Keys: " + ", ".join(analytics.FILTERABLE) + ", or 'tag:<key>'"},
                "as_of": {"type": "string", "description": "YYYY-MM-DD; default latest day in data"},
                "min_pct": {"type": "number"}, "min_abs": {"type": "number", "description": "in the chosen currency"},
                "currency": CUR,
            },
            "required": ["group_by"],
        },
    },
    {
        "name": "compare_periods",
        "description": "Compare total cost per group between a baseline period and a current period.",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "string", "description": "One of " + ", ".join(analytics.DIMENSIONS) + ", or 'tag:<key>'"},
                "baseline_start": {"type": "string"}, "baseline_end": {"type": "string"},
                "current_start": {"type": "string"}, "current_end": {"type": "string"},
                "filters": {"type": "object"}, "currency": CUR,
            },
            "required": ["group_by", "baseline_start", "baseline_end", "current_start", "current_end"],
        },
    },
    {
        "name": "cost_breakdown",
        "description": "Total cost per group over a date range.",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "string", "description": "One of " + ", ".join(analytics.DIMENSIONS) + ", or 'tag:<key>'"},
                "start": {"type": "string"}, "end": {"type": "string"}, "filters": {"type": "object"},
                "currency": CUR,
            },
            "required": ["group_by"],
        },
    },
    {
        "name": "adf_cost_breakdown",
        "description": "Azure Data Factory cost per pipeline, activity, activity_type, meter, factory or date. "
                       "Azure bills ADF per meter only, so pipeline/activity cost is the real billed meter cost "
                       "allocated by logged usage (DIU-hours, activity hours, run counts); '(unallocated)' is "
                       "factory-level cost that cannot be attributed. Returns cost, runs and cost_per_run.",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "string", "enum": ["pipeline", "activity", "activity_type", "meter",
                                                        "factory_name", "date"]},
                "start": {"type": "string"}, "end": {"type": "string"}, "currency": CUR,
            },
            "required": ["group_by"],
        },
    },
    {
        "name": "list_dimensions",
        "description": "List known values for each dimension, every tag key with its values, and the available date range.",
        "input_schema": {"type": "object", "properties": {}},
    },
]


def _run_tool(name: str, a: dict):
    if name == "get_cost_hikes":
        return analytics.detect_hikes(a["group_by"], a.get("filters"), a.get("as_of"),
                                      a.get("min_pct"), a.get("min_abs"), currency=a.get("currency", "local"))
    if name == "compare_periods":
        return analytics.compare_periods(a["group_by"], a["baseline_start"], a["baseline_end"],
                                         a["current_start"], a["current_end"], a.get("filters"),
                                         currency=a.get("currency", "local"))
    if name == "cost_breakdown":
        return analytics.breakdown(a["group_by"], a.get("start"), a.get("end"), a.get("filters"),
                                   currency=a.get("currency", "local"))
    if name == "adf_cost_breakdown":
        return adf_costs.breakdown(a["group_by"], a.get("start"), a.get("end"), a.get("currency", "local"))
    if name == "list_dimensions":
        return analytics.dimension_values()
    raise ValueError(f"unknown tool {name}")


def chat(messages: list[dict], max_steps: int = 10) -> str:
    if not config.ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    msgs = [{"role": m["role"], "content": m["content"]} for m in messages]
    for _ in range(max_steps):
        try:
            resp = client.messages.create(model=config.AGENT_MODEL, max_tokens=2048,
                                          system=SYSTEM, tools=TOOLS, messages=msgs)
        except anthropic.AuthenticationError as e:
            raise RuntimeError("ANTHROPIC_API_KEY was rejected by the Claude API; check the key") from e
        except anthropic.PermissionDeniedError as e:
            raise RuntimeError("The Claude API key is not allowed to use this model") from e
        except anthropic.RateLimitError as e:
            raise RuntimeError("The Claude API is rate limiting requests; try again shortly") from e
        except anthropic.BadRequestError as e:
            if "credit balance" in str(e).lower():
                raise RuntimeError("The Anthropic account has no API credit left; add credits under "
                                   "Plans & Billing in the Anthropic console") from e
            raise
        if resp.stop_reason != "tool_use":
            return "".join(b.text for b in resp.content if b.type == "text")
        msgs.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                try:
                    out, err = json.dumps(_run_tool(b.name, b.input), default=str), False
                except Exception as e:  # surface to the model so it can correct itself
                    out, err = f"Error: {e}", True
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": err})
        msgs.append({"role": "user", "content": results})
    return "I couldn't finish the analysis within the step limit; try a narrower question."


