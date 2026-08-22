from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any

import yaml


@dataclass(frozen=True, slots=True)
class ComponentPattern:
    category: str
    regex: Pattern[str]
    values: dict[str, Any]


@dataclass(frozen=True, slots=True)
class KnowledgeBase:
    version: str
    facts: tuple[dict[str, Any], ...]
    historical_references: tuple[dict[str, Any], ...]
    component_patterns: tuple[ComponentPattern, ...]

    def find_fact(self, subject: str, predicate: str) -> list[dict[str, Any]]:
        return [
            fact
            for fact in self.facts
            if fact.get("subject") == subject and fact.get("predicate") == predicate
        ]


def load_knowledge(directory: Path) -> KnowledgeBase:
    path = directory / "hardware.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    patterns: list[ComponentPattern] = []
    singular = {
        "motherboards": "motherboard",
        "cpus": "cpu",
        "gpus": "gpu",
        "servers": "complete_server",
        "workstations": "workstation",
        "chassis": "chassis",
        "coolers": "cooler",
        "psus": "psu",
        "storage": "storage",
        "nics": "nic",
        "backplanes": "backplane",
        "caddies": "drive_caddy",
        "hbas": "hba",
    }
    for group, entries in raw.get("component_patterns", {}).items():
        for entry in entries:
            values = {key: value for key, value in entry.items() if key != "pattern"}
            patterns.append(
                ComponentPattern(
                    category=singular.get(group, group.rstrip("s")),
                    regex=re.compile(entry["pattern"]),
                    values=values,
                )
            )
    return KnowledgeBase(
        version=str(raw.get("knowledge_version", "unknown")),
        facts=tuple(raw.get("facts", [])),
        historical_references=tuple(raw.get("historical_references", [])),
        component_patterns=tuple(patterns),
    )
