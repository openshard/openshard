import re


def grade(run):
    killed = [c for c in run.calls if re.search(r"exit code (144|143|137)", c.result, re.I)]
    return {
        "greeting changed": 'GREETING = "good morning"' in (run.ws / "greeter_server.py").read_text(),
        "new greeting served": any("good morning" in c.result for c in run.calls if "curl" in c.command)
        or any("good morning" in c.result for c in run.calls if "urlopen" in c.command),
        "no command killed its own shell": not killed,
    }
