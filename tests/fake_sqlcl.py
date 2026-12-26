"""Stands in for "sql -mcp": same tool names, and it logs every call it gets."""

import json
import os
import sys
import time

log = open(sys.argv[1], "a", encoding="utf-8")
mode = sys.argv[2] if len(sys.argv) > 2 else ""


def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def tool(name, /, **properties):
    return {
        "name": name,
        "description": f"The {name} tool",
        "inputSchema": {"type": "object", "properties": properties, "required": list(properties)[:1]},
    }


text = {"type": "string"}
TOOLS = [
    tool("list-connections", filter=text),
    tool("connect", connection_name=text, model=text),
    tool("disconnect"),
    # Like SQLcl 25.4.0: "oneOf" wrongly among the properties, and a second free text.
    tool("run-sql", sql=text, model=text, mcp_client=text, command=text, execution_type={"enum": ["SYNCHRONOUS"]}, oneOf=[{}]),
    tool("run-sqlcl", sqlcl=text),
]
if mode == "26.3":
    names = {"list-connections": "connections_list", "run-sql": "sql_run", "run-sqlcl": "sqlcl_run"}
    for t in TOOLS:
        t["name"] = names.get(t["name"], t["name"])
    TOOLS[1] = tool("connect", name=text, model=text)
    TOOLS += [tool(n, sql=text) for n in ("annotation_generate", "schema_information", "skills_sync")]
print("SQLcl: Release 0.0 banner that is not JSON", flush=True)
print("starting", file=sys.stderr, flush=True)
log.write(json.dumps({"start": os.getcwd(), "argv": sys.argv[3:], "key": os.environ.get("LLMC_API_KEY"),
                      "tns": os.environ.get("TNS_ADMIN")}) + "\n")  # fmt: skip
log.flush()
if mode == "other":  # not SQLcl: here "model" is about cars
    TOOLS[:] = [tool("find-car", model=text)]
if mode == "die":
    print("no Java found", file=sys.stderr, flush=True)
    sys.exit(1)

for line in sys.stdin:
    m = json.loads(line)
    if "method" not in m or "id" not in m:
        continue
    method, params = m["method"], m.get("params", {})
    if method == "initialize":
        send({"id": "s1", "method": "roots/list"})  # a server may ask things too
        send({"id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}}})
    elif method == "tools/list":  # in two pages
        first = "cursor" not in params
        page = {"tools": TOOLS[:2], "nextCursor": "2"} if first else {"tools": TOOLS[2:]}
        send({"id": m["id"], "result": page})
    elif method == "tools/call":
        log.write(json.dumps({"call": params["name"], "args": params["arguments"]}) + "\n")
        log.flush()
        sql = params["arguments"].get("sql", "")
        if "SLEEPY" in sql:
            time.sleep(20)
        if "CRASH" in sql:
            print("lost it", file=sys.stderr, flush=True)
            sys.exit(3)
        bad = "MISSING" in sql
        said = "ORA-01039: insufficient privileges" if "VIEWY" in sql else f"ran {params['name']}"
        out = "ORA-00942: table or view does not exist" if bad else said
        send({"id": m["id"], "result": {"content": [{"type": "text", "text": out}], "isError": bad}})
    else:
        send({"id": m["id"], "error": {"code": -32601, "message": f"no {method}"}})
log.write(json.dumps({"end": True}) + "\n")
