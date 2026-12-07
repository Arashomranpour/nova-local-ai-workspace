TOOLS = [{"type": "function", "function": {
    "name": "convert_units", "description": "Convert a value between km/miles, kg/lb or celsius/fahrenheit.",
    "parameters": {"type": "object", "properties": {"value": {"type": "number"},
                   "unit": {"type": "string", "enum": ["km", "miles", "kg", "lb", "c", "f"]}}, "required": ["value", "unit"]}}}]


def run(name, args):
    v, u = args["value"], args["unit"]
    table = {"km": (v * 0.621371, "miles"), "miles": (v / 0.621371, "km"), "kg": (v * 2.20462, "lb"),
             "lb": (v / 2.20462, "kg"), "c": (v * 9 / 5 + 32, "f"), "f": ((v - 32) * 5 / 9, "c")}
    out, unit = table[u]
    return {"ok": True, "result": round(out, 4), "unit": unit}
