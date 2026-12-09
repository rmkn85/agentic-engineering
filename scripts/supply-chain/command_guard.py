"""Check proposed commands as text. The agent sandbox controls filesystem access."""

import json
import posixpath
import re
import shlex
import sys
from pathlib import PurePosixPath


PROTECTED_PATH = re.compile(r"(?:^|[/=])(?:\.ssh|\.aws|\.env[^/]*)($|/)")
USER_NPMRC = re.compile(r"(?:^|=)(?:~[^/]*|\$HOME|\$\{HOME\}|/home/[^/]+|/root)/\.npmrc(?:$|/)")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
EXACT_VERSION = re.compile(r"^[A-Za-z0-9_.-]+(?:==|@)v?[0-9]+(?:\.[0-9]+){1,3}(?:[-+][\w.-]+)?$")
SHELLS = {"bash", "sh", "dash", "zsh", "ksh"}
RUNTIMES = SHELLS | {"node", "bun", "deno", "perl", "ruby", "php", "lua"}
DOWNLOADERS = {"curl", "wget"}
OUTPUT_OPTIONS = {"-o", "--output", "-O", "--output-document", ">", ">>"}
WRAPPERS = {"command", "env", "exec", "nice", "nohup", "sudo", "time", "timeout"}


def binary(value):
    return PurePosixPath(value).name


def exact_uv_tool(arguments):
    if "--from" in arguments:
        index = arguments.index("--from") + 1
        return index < len(arguments) and EXACT_VERSION.fullmatch(arguments[index])
    for value in arguments:
        if value.startswith("--from="):
            return EXACT_VERSION.fullmatch(value.split("=", 1)[1])
    target = next((value for value in arguments if not value.startswith("-")), "")
    return EXACT_VERSION.fullmatch(target)


def download_outputs(arguments):
    paths = set()
    for index, argument in enumerate(arguments):
        if argument in OUTPUT_OPTIONS and index + 1 < len(arguments):
            paths.add(arguments[index + 1])
        elif argument.startswith(("--output=", "--output-document=")):
            paths.add(argument.split("=", 1)[1])
    return {posixpath.normpath(path) for path in paths if path and path != "-"}


def check(command, depth=0):
    if depth > 4 or not isinstance(command, str) or not command.strip():
        return False
    # Retain newlines as command separators, including between pipeline stages.
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;()<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    tokens = list(lexer)
    if any(PROTECTED_PATH.search(token) or USER_NPMRC.search(token) for token in tokens):
        return False
    if any(
        token == "--ignore-scripts=false"
        or token.startswith("--exclude-newer")
        or token == "--min-release-age=0"
        or token == "--min-release-age" and tokens[index + 1:index + 2] == ["0"]
        for index, token in enumerate(tokens)
    ):
        return False

    pipeline_download = False
    downloaded_paths = set()
    stages = []
    stage = []
    for token in tokens + [";"]:
        if token and all(char in "|&;()\n" for char in token):
            if stage:
                stages.append((stage, token))
                stage = []
        else:
            stage.append(token)

    for words, separator in stages:
        while words and (ASSIGNMENT.match(words[0]) or binary(words[0]) in WRAPPERS):
            wrapper = binary(words.pop(0))
            while words and words[0].startswith("-"):
                flag = words.pop(0)
                if wrapper == "env" and flag in {"-u", "--unset"} and words:
                    words.pop(0)
            if wrapper == "timeout" and words:
                words.pop(0)
        if not words:
            continue
        executable, *arguments = words
        name = binary(executable) or executable
        python = re.fullmatch(r"(?:python|pypy)(?:\d+(?:\.\d+)*)?", name)
        if name in RUNTIMES or python:
            reads_json = bool(python) and arguments == ["-m", "json.tool"]
            if pipeline_download and not reads_json:
                return False
            if any(posixpath.normpath(arg) in downloaded_paths for arg in arguments):
                return False
        if posixpath.normpath(executable) in downloaded_paths:
            return False
        if name in {"source", "."} and arguments:
            if posixpath.normpath(arguments[0]) in downloaded_paths:
                return False
        if name in DOWNLOADERS:
            downloaded_paths.update(download_outputs(arguments))
        if pipeline_download and name == "tee":
            downloaded_paths.update(posixpath.normpath(arg) for arg in arguments if not arg.startswith("-"))
        if name in SHELLS:
            for index, option in enumerate(arguments[:-1]):
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", option):
                    if not check(arguments[index + 1], depth + 1):
                        return False
                    break
        if name == "npx" and ({"-y", "--yes"} & set(arguments)):
            return False
        if name == "uvx" and not exact_uv_tool(arguments):
            return False
        if (re.fullmatch(r"pip(?:\d+(?:\.\d+)?)?", name) and "install" in arguments
            or name.startswith("python") and "-m" in arguments and "pip" in arguments and "install" in arguments
            or name == "uv" and arguments[:2] == ["pip", "install"]):
            return False
        pipeline_download = (
            (pipeline_download or name in DOWNLOADERS)
            and "|" in separator and "||" not in separator
        )
    return True


def main():
    args = sys.argv[1:]
    try:
        if args == ["--hook"] or args == ["--cursor"]:
            payload = json.load(sys.stdin)
            command = (
                payload.get("command") if args == ["--cursor"]
                else payload.get("tool_input", {}).get("command")
            )
        elif len(args) == 1:
            command = args[0]
        else:
            return 2
        allowed = check(command)
    except (AttributeError, TypeError, ValueError, RecursionError):
        return 2
    if not allowed:
        return 2
    if args == ["--cursor"]:
        print('{"permission":"allow"}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
