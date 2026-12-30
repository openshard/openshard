from __future__ import annotations

# Directories that should never contribute evidence files.
_EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".openshard", ".git", "node_modules", ".venv", "venv", "env",
    "__pycache__", "dist", "build", ".tox", ".mypy_cache",
    ".pytest_cache", ".next", ".cache",
})


_DOMAIN_GLOB_PATTERNS: dict[str, list[str]] = {
    "cicd": [
        ".github/workflows/*",
        ".gitlab-ci.yml",
        "azure-pipelines.yml",
        "Jenkinsfile",
        "buildspec.yml",
        "Dockerfile",
        "docker-compose.yml",
    ],
    "tests": [
        "tests/*",
        "test_*.py",
        "*_test.py",
        "*.spec.js",
        "*.spec.ts",
        "*.test.js",
        "*.test.ts",
    ],
    "docs_onboarding": [
        "README*",
        "docs/*",
        "CONTRIBUTING*",
        "DEVELOPMENT*",
        "SETUP*",
        "ONBOARDING*",
    ],
}

_AUTH_NAME_TERMS: tuple[str, ...] = (
    "auth", "login", "session", "token", "jwt", "oauth",
    "middleware", "security",
)

_NO_FILES_MESSAGES: dict[str, str] = {
    "cicd":            "No CI/CD configuration files were found in the scanned repo.",
    "auth_security":   "No obvious auth-related code paths were found in this repo.",
    "tests":           "No test files were found.",
    "docs_onboarding": "No README or onboarding files were found.",
    "generic_review":  "",
    "terraform_iac":   "",
}

_MAX_FILES = 20


def no_files_message(domain: str) -> str:
    """Return the honest fallback message when no files were found for *domain*."""
    return _NO_FILES_MESSAGES.get(domain, "")
