"""Early strict TypeScript feedback using the installed platform toolchain.
The Docker gate remains mandatory and is authoritative for the generated app.
"""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .parsing import ParseError


def check_typescript(src: str, api: str) -> None:
    """One App.tsx next to api.ts."""
    check_typescript_files({"App.tsx": src}, api)


def check_typescript_files(files: dict[str, str], api: str, entries: list[str] | None = None) -> None:
    """Files given by their path under frontend/src (e.g. "sections/CustomersSection.tsx"), compiled next to
    api.ts in the same layout, so `import ... from "../api"` resolves as in the app. Errors name the file."""
    web = Path(__file__).resolve().parents[2] / "platform/web"
    compiler = web / "node_modules/typescript/bin/tsc"
    node = shutil.which("node")
    if not compiler.is_file() or not node:
        # API-only deployments still run the mandatory isolated Docker build.
        return
    with tempfile.TemporaryDirectory(prefix="svaga-check-", dir=web) as folder:
        path = Path(folder)
        (path / "api.ts").write_text(api, encoding="utf-8")
        for rel, src in files.items():
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_text(src, encoding="utf-8")
        result = subprocess.run([node, str(compiler), "--noEmit", "--strict", "--skipLibCheck",
            "--target", "ES2020", "--lib", "ES2020,DOM,DOM.Iterable", "--module", "ESNext",
            "--moduleResolution", "bundler", "--jsx", "react-jsx",
            *(entries or list(files))],
            capture_output=True, text=True, timeout=60, cwd=path)
        if result.returncode:
            # tsc names files relative to cwd: "sections/X.tsx(2,20): error ..." -> "frontend/src/sections/X.tsx..."
            error = re.sub(r"^(?=[\w./-]+\.tsx?\(\d+,\d+\))", "frontend/src/",
                           (result.stdout + result.stderr).replace("\\", "/"), flags=re.MULTILINE)
            raise ParseError("TypeScript compilation failed. Correct these errors before returning the file:\n" + error[:3500])


def check_numeric_formatting(src, contract):
    """Fixed precision must be an explicit contract requirement, not an invented UI choice."""
    import re
    if not re.search(r"\.toFixed\s*\(", src):
        return
    descriptions = " ".join(a.description for a in contract.spec.acceptance)
    explicit = re.search(r"(?:\b(?:two|[0-9]+) decimal (?:places|digits)\b|\bfixed[- ](?:decimal|precision)\b|\bcurrency\b|\bdollars\b)", descriptions, re.I)
    if not explicit:
        raise ParseError("Unrequested fixed-decimal display: remove toFixed(). Display numeric values with String(Number(value)), preserving null as empty. Only use fixed precision when an acceptance rule requires it.")
