from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "dist",
    "build",
    "out",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    "target",
    "coverage",
    ".turbo",
    ".vercel",
    "vendor",
    ".idea",
    ".vscode",
}

IGNORED_FILENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "bun.lock",
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
    "Cargo.lock",
    "composer.lock",
    ".DS_Store",
}

BINARY_OR_NOISE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp4",
    ".mp3",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pyc",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".map",
    ".min.js",
    ".min.css",
}

CODE_EXTS = {
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".py",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".java",
    ".kt",
    ".prisma",
    ".sql",
    ".graphql",
    ".gql",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
}

NETWORK_CALL_RE = re.compile(
    r"\b(fetch\s*\(|axios\.|useQuery|useMutation|trpc\.|apiClient|/api/)",
    re.I,
)


def is_secret_file(rel_path: str) -> bool:
    name = Path(rel_path).name.lower()
    if name in {".env.example", ".env.sample", ".env.template"}:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    if name.endswith((".pem", ".key", ".p12", ".pfx")) or name == "credentials.json":
        return True
    return False


@dataclass
class RepoSnapshot:
    stack_summary: str
    total_files: int
    packed_files: int
    context_text: str


def _score_seam_priority(rel_path: str, sample_content: str) -> int:
    """Higher score = packed earlier into the cached full-stack contract context."""
    low = rel_path.lower()
    name = Path(low).name
    score = 0

    if name in {"package.json", "pyproject.toml", "requirements.txt", "cargo.toml", "go.mod"}:
        score += 100
    if any(tok in low for tok in ("/api/", "routes", "router", "controllers", "handlers", "endpoints")):
        score += 90
    if name in {
        "route.ts",
        "route.js",
        "server.ts",
        "server.js",
        "app.ts",
        "app.js",
        "app.py",
        "main.py",
        "index.ts",
        "index.js",
        "urls.py",
        "views.py",
    }:
        score += 85
    if any(tok in low for tok in ("prisma", "schema", "models", "drizzle", "migrations", "supabase", "db")):
        score += 80
    if any(tok in low for tok in ("auth", "middleware", "session", "jwt", "guard")):
        score += 75
    if NETWORK_CALL_RE.search(sample_content):
        score += 60
    if any(tok in low for tok in ("test", "spec", "__tests__")):
        score -= 30

    return score


def detect_stack(repo_root: Path) -> str:
    found: list[str] = []
    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        try:
            txt = pkg_json.read_text(encoding="utf-8", errors="ignore").lower()
            for label, needle in [
                ("Next.js", '"next"'),
                ("React", '"react"'),
                ("Vite", '"vite"'),
                ("Express", '"express"'),
                ("Fastify", '"fastify"'),
                ("Hono", '"hono"'),
                ("NestJS", '"@nestjs/core"'),
                ("Prisma", '"prisma"'),
                ("Drizzle", '"drizzle-orm"'),
                ("Supabase", '"@supabase/supabase-js"'),
                ("tRPC", '"@trpc/server"'),
            ]:
                if needle in txt:
                    found.append(label)
        except OSError:
            pass

    for py_manifest in ("pyproject.toml", "requirements.txt"):
        p = repo_root / py_manifest
        if p.is_file():
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore").lower()
                for label, needle in [
                    ("FastAPI", "fastapi"),
                    ("Flask", "flask"),
                    ("Django", "django"),
                    ("SQLAlchemy", "sqlalchemy"),
                    ("SQLModel", "sqlmodel"),
                    ("Pydantic", "pydantic"),
                ]:
                    if needle in txt and label not in found:
                        found.append(label)
            except OSError:
                pass

    return " + ".join(found) if found else "Auto-detected web stack"


def build_repo_snapshot(
    repo_root: Path,
    max_context_chars: int = 180_000,
    max_single_file_chars: int = 16_000,
) -> RepoSnapshot:
    repo_root = repo_root.resolve()
    all_rel_files: list[str] = []
    candidates: list[tuple[int, str, str]] = []

    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".git")
        )
        for fname in sorted(filenames):
            if fname in IGNORED_FILENAMES:
                continue
            full = Path(dirpath) / fname
            rel = full.relative_to(repo_root).as_posix()

            if is_secret_file(rel):
                continue

            ext = full.suffix.lower()
            if ext in BINARY_OR_NOISE_EXTS:
                continue

            all_rel_files.append(rel)

            if ext not in CODE_EXTS and fname not in {"Dockerfile", "Makefile", ".env.example"}:
                continue

            try:
                if full.stat().st_size > 120_000:
                    continue
                content = full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            if not content.strip():
                continue

            score = _score_seam_priority(rel, content[:6000])
            if score > 0 or len(all_rel_files) <= 40:
                candidates.append((score, rel, content))

    candidates.sort(key=lambda item: (-item[0], item[1]))

    stack = detect_stack(repo_root)
    tree_preview = "\n".join(f"- {p}" for p in all_rel_files[:400])
    if len(all_rel_files) > 400:
        tree_preview += f"\n... (+{len(all_rel_files) - 400} more files; use search_repo / read_file)"

    sections: list[str] = [
        f"# TARGET REPOSITORY SNAPSHOT\nDetected Stack: {stack}\nTotal Source Files: {len(all_rel_files)}\n",
        "## Repository File Tree\n" + tree_preview,
        "## Key Full-Stack Seam Files (Routes, Schemas, Auth, UI Network Callers)",
    ]

    used_chars = sum(len(s) for s in sections)
    packed_count = 0

    for score, rel, content in candidates:
        snippet = content
        if len(snippet) > max_single_file_chars:
            snippet = (
                snippet[:max_single_file_chars]
                + f"\n... [truncated at {max_single_file_chars} chars; call read_file('{rel}') for rest]"
            )
        block = f"\n### FILE: {rel} (seam_priority={score})\n```\n{snippet}\n```"
        if used_chars + len(block) > max_context_chars:
            continue
        sections.append(block)
        used_chars += len(block)
        packed_count += 1

    return RepoSnapshot(
        stack_summary=stack,
        total_files=len(all_rel_files),
        packed_files=packed_count,
        context_text="\n\n".join(sections),
    )
