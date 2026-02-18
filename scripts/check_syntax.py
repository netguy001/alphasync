import ast, sys, pathlib

root = pathlib.Path(__file__).resolve().parent.parent
for f in ["app/main.py", "app/services/trading_service.py"]:
    fp = root / f
    try:
        ast.parse(fp.read_text(encoding="utf-8"))
        print(f"{f}: OK")
    except SyntaxError as e:
        print(f"{f}: SYNTAX ERROR - {e}")
        sys.exit(1)
print("All files OK")
