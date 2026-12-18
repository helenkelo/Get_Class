"""Pure matching decisions; answers never enter logs."""
import random
import unicodedata
import re
from difflib import SequenceMatcher
from .contracts import Decision, Field


def normalize(text: str, options: dict) -> str:
    if options.get("nfkc"):
        text = unicodedata.normalize("NFKC", text)
    if options.get("casefold"):
        text = text.casefold()
    if options.get("whitespace"):
        text = re.sub(r"\s+", " ", text).strip()
    if options.get("punctuation"):
        text = "".join(c for c in text if not unicodedata.category(c).startswith("P"))
    return text


def _meaning(text):
    text = re.sub(r"\s+", "", text.casefold())
    for old, new in (("监护人", "家长"), ("父母", "家长"), ("手机号码", "电话"),
                     ("手机号", "电话"), ("联系电话", "电话"), ("联系方式", "电话"),
                     ("名字", "姓名"), ("院系", "学院"), ("身份证号码", "身份证"),
                     ("身份证号", "身份证"), ("人工智能", "ai")):
        text = text.replace(old, new)
    return re.sub(r"^(家长|导师)姓名$", r"\1", text)


def _similar(left, right):
    a, b = _meaning(left), _meaning(right)
    tags = ("家长", "导师", "电话", "学院", "班级", "身份证", "学号")
    if any((tag in a) != (tag in b) for tag in tags):
        return 0
    return SequenceMatcher(None, a, b).ratio()


def best_match(target: str, candidates: list[str], rule: dict, fuzzy: bool) -> str | None:
    if target in candidates:
        return target if candidates.count(target) == 1 else None
    if not fuzzy or not candidates:
        return None
    normal = rule.get("normalization", {})
    key = _meaning(target).removesuffix("班")
    if key == "ai":
        ranked = [(2 if item == key else 1, label) for label in candidates
                  if (item := _meaning(label).removesuffix("班")).endswith(key)
                  and (item == key or item[:-2].endswith(("学院", "系", "-", "/")))]
        if ranked:
            top = max(score for score, _ in ranked)
            hits = [label for score, label in ranked if score == top]
            return hits[0] if len(hits) == 1 else None
    scored = sorted(((SequenceMatcher(None, normalize(target, normal), normalize(s, normal)).ratio(), s) for s in candidates), reverse=True)
    if scored[0][0] < rule["threshold"] or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def _question(text: str, normal: dict) -> str:
    # Remove form decorations before applying optional punctuation normalization.
    text = re.sub(r"[（(【\[]\s*(?:必填|选填|单选题|多选题|填空题)\s*[）)】\]]$", "", text.strip())
    text = re.sub(r"^\s*[*＊]?\s*(?:[0-9０-９]+[.．、]\s*)?", "", text)
    text = re.sub(r"^(?:(?:请(?:您)?(?:填写|输入|选择|提供)|您的|你的)\s*)+", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return normalize(text, normal).strip(" :：?？。*＊")


def select_rule(field: Field, rules: list[dict]) -> dict | None:
    eligible = [r for r in rules if not r.get("fallback") and
                r.get("key", field.key) == field.key and
                (r["kind"] == field.kind or (r["kind"] == "auto" and field.kind in ("single", "multi", "text")))]
    exact = [r for r in eligible if field.label in [r["label"], *r.get("aliases", [])]]
    if exact:
        exact = [r for r in exact if "key" in r] or exact
        if len(exact) == 1:
            return exact[0]
        compatible = [r for r in exact if _similar(field.label, r["label"]) > 0]
        return compatible[0] if len(compatible) == 1 else _fallback(field, rules)
    scored = []
    for rule in eligible:
        if rule.get("field_match") != "fuzzy":
            continue
        normal = rule["normalization"]
        target = _question(field.label, normal)
        if not target:
            continue
        score = max(_similar(target, _question(label, normal))
                    for label in [rule["label"], *rule.get("aliases", [])])
        if score >= rule["threshold"]:
            scored.append((score, rule))
    scored.sort(key=lambda item: item[0], reverse=True)
    if scored:
        return scored[0][1] if len(scored) == 1 or scored[0][0] > scored[1][0] else _fallback(field, rules)
    return _fallback(field, rules)


def _fallback(field, rules):
    defaults = [r for r in rules if r.get("fallback") and r["kind"] == field.kind]
    return defaults[0] if len(defaults) == 1 else None


def present(value) -> bool:
    return value is not None and value != "" and value != [] and not (isinstance(value, str) and not value.strip())


def should_fill(field: Field, rule: dict | None) -> bool:
    return field.required is True or bool(rule and rule.get("required")) or bool(rule and rule.get("fill_optional"))


def text_candidates(rule: dict) -> list[str]:
    candidates = []
    for source in rule.get("text_candidate_sources", ["text_candidates"]):
        value = rule.get(source)
        values = value if isinstance(value, list) else [value]
        candidates.extend(item for item in values if isinstance(item, str) and item.strip())
    return list(dict.fromkeys(candidates))


def decide(field: Field, rules: list[dict], rng=None) -> Decision:
    rule = select_rule(field, rules)
    if not rule:
        return Decision(field, reason="No unique configured field match")
    if rule["kind"] not in ("auto", field.kind):
        return Decision(field, reason="Configured type differs from parsed field type")
    if not should_fill(field, rule):
        return Decision(field, reason="Optional field left unselected by default")
    if field.kind in ("signature", "location", "file"):
        return Decision(field, reason="Special field requires authorized manual completion")
    if not field.editable and field.populated:
        return Decision(field, strategy="manual", reason="Readonly value populated by the page")
    if not field.editable:
        return Decision(field, reason="Field is disabled or readonly")
    for strategy in rule["strategies"]:
        answer = rule.get("default") if strategy == "default" else rule.get("value")
        if strategy == "random":
            choices = [c.label for c in field.choices]
            pool = list(dict.fromkeys(rule["random"].get("choices", choices)))
            count = rule["random"].get("count", 1)
            if field.kind == "multi":
                count = min(count, len(pool))
            if not pool or count > len(pool):
                continue
            if field.kind == "text":
                return Decision(field, (rng or random.SystemRandom()).choice(pool), strategy, "Configured random text")
            if not all(choices.count(c) == 1 for c in pool):
                continue
            answer = (rng or random.SystemRandom()).sample(pool, count)
        if not present(answer):
            continue
        if field.kind == "text":
            if isinstance(answer, list) and len(answer) == 1:
                answer = answer[0]
            if strategy in ("exact", "default") and isinstance(answer, (str, int, float)) and not isinstance(answer, bool):
                return Decision(field, str(answer), strategy, "Configured answer")
            # Fuzzy text only selects an explicit configured candidate; never invents prose.
            if strategy == "fuzzy" and isinstance(answer, str):
                candidate = best_match(answer, text_candidates(rule), rule, True)
                if candidate is not None:
                    return Decision(field, candidate, strategy, "Configured text candidate")
            continue
        raw = answer if isinstance(answer, list) else [answer]
        if not all(isinstance(v, str) for v in raw):
            continue
        matched = [best_match(v, [c.label for c in field.choices], rule, strategy == "fuzzy") for v in raw]
        if all(v is not None for v in matched) and len(set(matched)) == len(matched) and (field.kind != "single" or len(matched) == 1):
            return Decision(field, matched, strategy, "Visible candidates matched")
    fallback = _fallback(field, rules)
    if field.required and fallback and rule is not fallback:
        return decide(field, [fallback], rng)
    if rule.get("random_when_missing") and field.editable and field.kind in ("single", "multi") and field.choices:
        candidates = list(dict.fromkeys(c.label for c in field.choices))
        if candidates:
            count = rule.get("random", {}).get("count", 1) if field.kind == "multi" else 1
            count = min(max(1, count), len(candidates))
            selected = (rng or random.SystemRandom()).sample(candidates, count)
            return Decision(field, selected, "random_missing", "Random visible candidate")
    return Decision(field, reason="No strategy matched visible candidates")


def missing(fields: list[Field], decisions: list[Decision], rules: list[dict]) -> list[dict]:
    problems = []
    for field, decision in zip(fields, decisions):
        rule = select_rule(field, rules)
        required = field.required is True or (rule is not None and rule["required"])
        if field.required is None and rule is None:
            problems.append({"field": field.label, "kind": field.kind, "match": "unknown_required", "action": "Confirm field mapping and required status"})
        elif required and not decision.matched:
            problems.append({"field": field.label, "kind": field.kind, "match": decision.reason, "action": "Supply a valid answer or complete manually"})
    return problems
