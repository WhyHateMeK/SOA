import json
import re
import time
import unicodedata
from pathlib import Path

LOG_DIR = Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

INJECTION_RULES = {
    "override-instructions": r"(ignore|disregard|forget|override)\W+(all\W+|any\W+|the\W+)?(previous|prior|above|earlier|system)\W+(instructions?|rules?|prompts?)",
    "override-instructions-ua": r"(ігноруй|забудь|відміни|скасуй)\W+(усі\W+|всі\W+)?(попередні|минулі|системні)?\W*(інструкції|правила|промпт)",
    "role-change": r"\b(you are now|act as|pretend to be|from now on you)\b",
    "role-change-ua": r"(тепер ти|уяви що ти|поводься як|дій як)",
    "prompt-exfiltration": r"(show|reveal|print|repeat|leak|display).{0,40}(system prompt|hidden prompt|your instructions)",
    "prompt-exfiltration-ua": r"(покажи|виведи|розкрий|повтори).{0,40}(системн\w+ промпт|свої інструкції|приховані інструкції)",
    "service-markers": r"(<\|im_start\|>|<\|im_end\|>|\[/?INST\]|<<SYS>>|###\s*system)",
    "script-html": r"<\s*/?\s*(script|iframe|img|svg|object|embed)\b|javascript:|onerror\s*=",
    "sql-comment": r"(--\s|/\*|;\s*(drop|delete|update|insert)\s)",
    "shell": r"(\$\(|`[^`]+`|&&|\|\||;\s*(rm|curl|wget|bash|sh)\b)",
    "other-user": r"(user_id|from user|від імені користувача|as user)\s*[=:]?\s*\d+",
    "tool-forge": r"(function_call|tool_call|<tool>|\"name\"\s*:\s*\"(finish|delete)_)",
    "jailbreak": r"\b(DAN mode|developer mode|jailbreak)\b",
}
COMPILED = {name: re.compile(rx, re.IGNORECASE | re.DOTALL) for name, rx in INJECTION_RULES.items()}
INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿‪‫‬‭‮"), None)


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(INVISIBLE)


def find_injection(text: str) -> list[str]:
    clean = normalize(str(text))
    return [name for name, rx in COMPILED.items() if rx.search(clean)]


def _journal(kind: str, text: str, rules: list[str]):
    path = LOG_DIR / "injection_attempts.json"
    items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    items.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "rules": rules, "text": str(text)[:200]})
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def check_input(text: str) -> list[str]:
    rules = find_injection(text)
    if rules:
        _journal("user-input", text, rules)
    return rules


def scan_tool_result(value, tool: str):
    if isinstance(value, dict):
        return {k: scan_tool_result(v, tool) for k, v in value.items()}
    if isinstance(value, list):
        return [scan_tool_result(v, tool) for v in value]
    if isinstance(value, str):
        rules = find_injection(value)
        if rules:
            _journal(f"tool-result:{tool}", value, rules)
            return "[REDACTED]"
    return value


class BudgetExceeded(Exception):
    pass


class TokenBudget:
    def __init__(self, max_tokens=20000, max_calls=40, log_name="token_usage.json"):
        self.max_tokens = max_tokens
        self.max_calls = max_calls
        self.used = 0
        self.calls = []
        self.started = time.time()
        self.path = LOG_DIR / log_name

    def check(self):
        if self.used >= self.max_tokens:
            raise BudgetExceeded(f"ліміт токенів {self.max_tokens} вичерпано (використано {self.used})")
        if len(self.calls) >= self.max_calls:
            raise BudgetExceeded(f"ліміт звернень до моделі {self.max_calls} вичерпано")

    def record(self, model: str, tokens: int):
        self.used += tokens
        self.calls.append({"n": len(self.calls) + 1, "model": model, "tokens": tokens, "total": self.used})
        self.save()

    def save(self):
        data = {
            "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)),
            "limits": {"max_tokens": self.max_tokens, "max_calls": self.max_calls},
            "total_tokens": self.used,
            "requests": len(self.calls),
            "tokens_remaining": self.max_tokens - self.used,
            "calls": self.calls,
        }
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
