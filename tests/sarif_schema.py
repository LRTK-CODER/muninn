import json
import sys
from pathlib import Path
from typing import Any

from jsonschema.validators import validator_for

SCHEMA_FILE = Path(__file__).parent / "data" / "sarif" / "sarif-schema-2.1.0.json"


def schema_errors(document: Any) -> list[str]:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    validator = validator_for(schema)(schema)
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in validator.iter_errors(document)
    ]


def main(argv: list[str]) -> int:
    document = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    errors = schema_errors(document)
    if errors:
        sys.stdout.write("\n".join(errors) + "\n")
        return 1
    count = sum(len(run.get("results", [])) for run in document["runs"])
    sys.stdout.write(f"valid, {count} results\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
