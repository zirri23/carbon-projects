"""Official PreToolUse boundary. Only completion itself is a local Google action."""
import json
import sys
try:
    name=json.load(sys.stdin).get("toolCall",{}).get("name")
except (ValueError,TypeError,AttributeError):
    name=None
print(json.dumps({"decision":"allow"} if name=="finish" else {"decision":"deny","reason":"Return a scoped JSON action through the finish tool."}))
