"""Find the one entity a person named, for a home_assistant_call request that gives a name instead of a target.

A wrong match changes the wrong device, so this rule is stricter than the find tool's (verification.find_row):

1. The domain comes from the service. light.turn_on searches lights only. A service whose domain holds no
   entities of its own (homeassistant.turn_on) is not accepted by name; the request must give the entity id.
2. Whole words. A name is cut into words at every character that is not a letter, a digit or a combining mark,
   after Unicode NFKC and case folding, with invisible format characters removed. A mark stays in its word:
   Thai and Devanagari write vowels as marks, so "กัน" and "กิน" are two words, not one. Each word of the
   request, except the domain words of point 4, must equal a word of the entity's friendly name or object id:
   "lamp" does not fit "lamppost".
3. Exact name. A friendly name with the same words in the same order is exact. One exact name in the domain is
   the match, also when longer names fit too. Two exact names are two candidates, not a match.
4. The kind of the device is not part of its name. For light.turn_on the words "light" and "lights" are domain
   words: in general the domain, and the domain with "s" or "es". A domain with "_" (media_player) has none. An
   entity fits when it holds every other word of the request, so "office overhead light" fits "Office Overhead".
   A request of domain words only ("light") keeps them all. The first of these groups that is not empty counts:
   a. the exact names (point 3);
   b. for a request with a domain word and another word, the friendly names that are exact when both sides write
      each domain word in one form: "den lights" takes "Den Light" before "Den";
   c. the friendly names equal to the request without its domain words;
   d. every entity that fits.
5. Every entity in that group is counted, not only the rows shown. One in all is the match; two or more are
   candidates, and nothing is sent.
6. Credential-like and password-mode entities never match and never show as candidates.

The hostile cases for this rule are in tests/test_name_match.py (CORPUS); add a case there.
"""
from __future__ import annotations

import re
import unicodedata

from relay_reads import PRIVATE, password_state

ENTITY_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
MAX_NAME_LENGTH = 120
MAX_CANDIDATES = 10
# Services of these domains act on entities of other domains, so a name cannot pick the domain for them.
NO_OWN_ENTITIES = frozenset({"homeassistant"})


def in_word(char):
    """Return True for a letter, a digit or a combining mark (Unicode category M)."""
    return char.isalnum() or unicodedata.category(char).startswith("M")


def name_words(text):
    """Return the words of a name: NFKC, case folded, format characters dropped, cut at what in_word refuses.

    A word of marks only (a stray mark after a space) is no word: it holds no letter or digit to match on.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    words, current = [], ""
    for char in folded + " ":
        if unicodedata.category(char) == "Cf":
            continue
        if in_word(char):
            current += char
            continue
        if any(part.isalnum() for part in current):
            words.append(current)
        current = ""
    return words


def entity_row(row, domain):
    """Return (entity_id, friendly name, state) for a state row of the domain that may match, or None."""
    entity_id = row.get("entity_id")
    state = row.get("state")
    if not isinstance(entity_id, str) or not ENTITY_RE.fullmatch(entity_id) or not isinstance(state, str):
        return None
    entity_domain, object_id = entity_id.split(".", 1)
    if entity_domain != domain or PRIVATE.search(object_id) or password_state(row):
        return None
    attributes = row.get("attributes")
    friendly = attributes.get("friendly_name") if isinstance(attributes, dict) else None
    return entity_id, friendly if isinstance(friendly, str) else "", state


def resolve(states, name, service):
    """Match a name to the entities of the service's domain.

    Return {"entity_id": ...} for the one match, or {"candidates": [...], "total": n} when none or several fit.
    Raise ValueError for a name or service that cannot be matched at all.
    """
    if not isinstance(name, str) or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"name must be text of at most {MAX_NAME_LENGTH} characters")
    words = name_words(name)
    if not words:
        raise ValueError("name must hold a letter or a digit")
    domain = service.split(".", 1)[0]
    if domain in NO_OWN_ENTITIES:
        raise ValueError(f"{service} acts on other domains: give target.entity_id, not a name")
    # No word of a name holds "_", so for a domain like media_player none of these ever equals a word.
    domain_words = {domain, domain + "s", domain + "es"}
    core = [word for word in words if word not in domain_words] or words

    def one_form(some_words):
        return [domain if word in domain_words else word for word in some_words]

    exact, same_form, core_exact, fitting = [], [], [], []
    for row in states:
        found = entity_row(row, domain) if isinstance(row, dict) else None
        if found is None:
            continue
        entity_id, friendly, state = found
        friendly_words = name_words(friendly)
        searched = set(friendly_words) | set(name_words(entity_id.split(".", 1)[1]))
        if not all(word in searched for word in core):
            continue
        candidate = {"entity_id": entity_id, "name": friendly[:120], "state": state[:120],
                     "other_words": len(searched - set(words))}
        fitting.append(candidate)
        if friendly_words == words:
            exact.append(candidate)
        if core != words and one_form(friendly_words) == one_form(words):
            same_form.append(candidate)
        if friendly_words == core:
            core_exact.append(candidate)
    chosen = exact or same_form or core_exact or fitting
    if len(chosen) == 1:
        return {"entity_id": chosen[0]["entity_id"]}
    # The closest name first, as the find tool orders them: the device before its extra sensors and buttons.
    chosen.sort(key=lambda item: (item["other_words"], item["entity_id"]))
    shown = [{key: item[key] for key in ("entity_id", "name", "state")} for item in chosen[:MAX_CANDIDATES]]
    return {"candidates": shown, "total": len(chosen)}
