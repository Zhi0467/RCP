"""Stdlib host bootstrap; shipped verbatim with its source dependencies."""

from __future__ import annotations

import json
import sys
import types


def main() -> None:
    payload = json.load(sys.stdin)
    for name in sorted({name.rpartition(".")[0] for name in payload["sources"]} | {"rcp"}):
        module = types.ModuleType(name)
        module.__path__ = []
        sys.modules[name] = module
    for name, source in payload["sources"].items():
        module = types.ModuleType(name)
        module.__file__ = name.replace(".", "/") + ".py"
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    result = sys.modules[payload.get("entry", "rcp.browser.host")].dispatch(payload["request"])
    print(json.dumps(result))


if __name__ == "__main__":
    main()
