import path from "path";
import { NextResponse } from "next/server";

export async function GET() {
  const repoRoot = path.resolve(process.cwd(), "..");
  const bat = [
    "@echo off",
    "title TheZero Desktop Launcher",
    `cd /d "${repoRoot}"`,
    'if exist ".venv\\Scripts\\thezero.exe" (',
    '  ".venv\\Scripts\\thezero.exe" ui',
    ") else (",
    "  echo TheZero virtual environment not found in %cd%\\.venv.",
    "  python -m venv .venv",
    '  ".venv\\Scripts\\python.exe" -m pip install -e ".[dev,voice]"',
    '  ".venv\\Scripts\\thezero.exe" ui',
    ")",
    "",
  ].join("\r\n");

  return new NextResponse(bat, {
    status: 200,
    headers: {
      "Content-Type": "application/x-msdos-program",
      "Content-Disposition": 'attachment; filename="Launch-TheZero-Desktop.bat"',
    },
  });
}
