
import sys, json
events = []
def hook(event, args):
    if event in ("sqlite3.connect", "pymysql.connect"):
        events.append(event)
    elif event == "open":
        try:
            mode = str(args[1])
        except Exception:
            mode = ""
        if any(c in mode for c in "wax+"):
            events.append("open:" + str(args[0])[:60])
    elif event == "import":
        name = str(args[0])
        if name.split(".")[0] in {"sqlalchemy", "httpx", "alembic"}:
            events.append("import:" + name)
sys.addaudithook(hook)
argv = ["--corpus", sys.argv[1], "--out", sys.argv[2], "--overwrite"]
import runpy
sys.argv = ["E:\题库系统\question-bank-system\backend\tools\inspect_import_corpus.py"] + argv
try:
    runpy.run_path("E:\题库系统\question-bank-system\backend\tools\inspect_import_corpus.py", run_name="__main__")
except SystemExit as exc:
    code = exc.code
else:
    code = 0
print("EVENTS=" + json.dumps(sorted(set(events))))
print("CODE=" + str(code))
