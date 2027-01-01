"""The programs and subcommands :mod:`check_command` recognises as checks. Data only."""

from __future__ import annotations

KIND_TEST = "test"
KIND_LINT = "lint"
KIND_TYPECHECK = "typecheck"
KIND_BUILD = "build"
KIND_OTHER = "other"
CHECK_KINDS: frozenset[str] = frozenset({KIND_TEST, KIND_LINT, KIND_TYPECHECK, KIND_BUILD})

# Setup steps that may precede a check without making its failure ambiguous.
_SETUP_PROGRAMS = frozenset({
    "cd", "pushd", "popd", "set-location", "sl", "export", "set", "unset", "source", ".",
    "activate", "true", ":", "set-strictmode",
})
# Wrappers whose next word is the program that actually runs.
_WRAPPERS = frozenset({"env", "time", "command", "exec", "nice", "nohup", "sudo", "xvfb-run"})
_RUNNERS = {"poetry": "run", "pipenv": "run", "hatch": "run", "pdm": "run", "rye": "run"}
_UV_RUN_VALUE_FLAGS = frozenset({"--with", "--from"})
_PYTHONS = frozenset({"python", "python3", "py", "pypy", "pypy3"}) | {f"python3.{n}" for n in range(8, 16)}
_NODE_EXEC = frozenset({"npx", "bunx", "pnpx", "uvx"})
_NODE_VALUE_FLAGS = frozenset({"--import", "--require", "-r", "--loader", "--experimental-loader"})
_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
# Package-manager flags that take a value (``pnpm --filter api test``).
_PM_VALUE_FLAGS = frozenset({
    "--filter", "-f", "-c", "--dir", "--prefix", "--workspace", "-w", "--cwd", "--config",
})
_PM_SUBCOMMANDS_EXEC = frozenset({"exec", "dlx", "x"})

_BINARIES: dict[str, str] = {
    "pytest": KIND_TEST, "py.test": KIND_TEST, "jest": KIND_TEST, "vitest": KIND_TEST,
    "mocha": KIND_TEST, "rspec": KIND_TEST, "tox": KIND_TEST, "nox": KIND_TEST, "ctest": KIND_TEST,
    "ava": KIND_TEST, "phpunit": KIND_TEST, "bats": KIND_TEST,
    "ruff": KIND_LINT, "flake8": KIND_LINT, "pylint": KIND_LINT, "eslint": KIND_LINT,
    "golangci-lint": KIND_LINT, "shellcheck": KIND_LINT, "tflint": KIND_LINT, "stylelint": KIND_LINT,
    "biome": KIND_LINT, "markdownlint": KIND_LINT, "actionlint": KIND_LINT, "rubocop": KIND_LINT,
    "yamllint": KIND_LINT, "hadolint": KIND_LINT,
    "mypy": KIND_TYPECHECK, "pyright": KIND_TYPECHECK, "tsc": KIND_TYPECHECK, "vue-tsc": KIND_TYPECHECK,
    "basedpyright": KIND_TYPECHECK,
}
# Formatters are checks only in their check-only mode; otherwise they rewrite files.
_FORMATTER_CHECK_FLAGS: dict[str, frozenset[str]] = {
    "black": frozenset({"--check", "--diff"}),
    "isort": frozenset({"--check", "--check-only", "-c", "--diff"}),
    "prettier": frozenset({"--check", "-c", "--list-different", "-l"}),
    "gofmt": frozenset({"-l", "-d"}),
}
_PYTHON_MODULES: dict[str, str] = {
    "pytest": KIND_TEST, "unittest": KIND_TEST, "tox": KIND_TEST, "nox": KIND_TEST,
    "ruff": KIND_LINT, "flake8": KIND_LINT, "pylint": KIND_LINT,
    "mypy": KIND_TYPECHECK, "pyright": KIND_TYPECHECK,
    "build": KIND_BUILD, "compileall": KIND_BUILD,
}
# Subcommand tools: ``go test``, ``cargo clippy``...
_SUBCOMMANDS: dict[str, dict[str, str]] = {
    "go": {"test": KIND_TEST, "vet": KIND_LINT, "build": KIND_BUILD},
    "cargo": {"test": KIND_TEST, "nextest": KIND_TEST, "clippy": KIND_LINT, "check": KIND_TYPECHECK,
              "build": KIND_BUILD},
    "dotnet": {"test": KIND_TEST, "build": KIND_BUILD},
    "mvn": {"test": KIND_TEST, "verify": KIND_TEST, "package": KIND_BUILD},
    "mvnw": {"test": KIND_TEST, "verify": KIND_TEST, "package": KIND_BUILD},
    "gradle": {"test": KIND_TEST, "check": KIND_TEST, "build": KIND_BUILD},
    "gradlew": {"test": KIND_TEST, "check": KIND_TEST, "build": KIND_BUILD},
    "make": {"test": KIND_TEST, "check": KIND_TEST, "lint": KIND_LINT, "build": KIND_BUILD},
    "deno": {"test": KIND_TEST, "lint": KIND_LINT, "check": KIND_TYPECHECK},
    "terraform": {"validate": KIND_LINT, "test": KIND_TEST},
    "rake": {"test": KIND_TEST, "spec": KIND_TEST},
    "rails": {"test": KIND_TEST, "test:system": KIND_TEST},
    "mix": {"test": KIND_TEST},
    "swift": {"test": KIND_TEST},
    "dart": {"test": KIND_TEST, "analyze": KIND_LINT},
    "flutter": {"test": KIND_TEST, "analyze": KIND_LINT},
    "sbt": {"test": KIND_TEST},
    "composer": {"test": KIND_TEST},
    "ty": {"check": KIND_TYPECHECK},
    "phpstan": {"analyse": KIND_TYPECHECK, "analyze": KIND_TYPECHECK},
    "playwright": {"test": KIND_TEST},
    "turbo": {"test": KIND_TEST, "lint": KIND_LINT, "typecheck": KIND_TYPECHECK, "build": KIND_BUILD},
    "nx": {"test": KIND_TEST, "lint": KIND_LINT, "build": KIND_BUILD},
}
