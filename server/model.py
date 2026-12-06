"""Thin adapter around Karar with question-ID mapping, permutation averaging, and FakeKarar.

Questions reach Karar exactly as in training (train/compose.py, eval/questions_canonical.py):
key "tg_<id>" and the full form {"type": "choice", "instructions": <canonical text>,
"criteria": {label: description}}. Karar then uses "tg_<id>" as the prompt field name.
"""
from __future__ import annotations

import hashlib
import importlib
import time
from typing import Any, Callable, Protocol, Sequence

from gate.questions import QUESTION_OPTIONS, QUESTION_TEXTS
from server.fair_lock import PriorityLock
from server.prompt_guard import control_strings, neutralise, neutralise_schema
from server.settings import DEFAULT_MODEL_ID, MAX_QUESTIONS

_ORDER_BIAS = 0.05


KEY_PREFIX = "tg_"
Measure = Callable[[Callable[[], object]], tuple[object, float, "float | None"]]


def karar_key(qid: str) -> str:
    """Training-time field key for a question id (the trainer's `soru_key`)."""
    return f"{KEY_PREFIX}{qid}"


def canonicalize_questions(questions: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Keep at most the known questions and replace client descriptions with canonical text."""
    if not questions or len(questions) > MAX_QUESTIONS:
        raise ValueError("questions must contain between 1 and 3 known ids")
    cleaned: dict[str, dict[str, str]] = {}
    for qid, options in questions.items():
        if qid not in QUESTION_TEXTS:
            raise ValueError("unknown question id")
        expected = QUESTION_OPTIONS[qid]
        if set(options) != set(expected):
            raise ValueError("option labels must match the known set")
        cleaned[qid] = dict(expected)
    return cleaned


class KararProtocol(Protocol):
    """Protocol matching `karar.Karar.sor(text, questions) -> dict`."""

    def sor(self, text: str, questions: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Return probability distribution over option labels for each question key."""


class FakeKarar:
    """Deterministic fake decision model for unit and integration testing without a GPU."""

    def __init__(self, model_id_or_path: str = "fake-turnike-9b", **kwargs: Any) -> None:
        """Initialize FakeKarar with optional preset overrides."""
        self.model_id_or_path = model_id_or_path
        self.kwargs = kwargs
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def sor(self, text: str, questions: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Compute deterministic probabilities. Option order changes the distribution."""
        self.calls.append((text, questions))
        lower_text = text.lower()
        out: dict[str, dict[str, float]] = {}
        for key, opts in questions.items():
            q_text, labels = _fake_labels(key, opts)
            out[key] = self._score_question(lower_text, q_text, labels)
        return out

    def _score_question(self, lower_text: str, q_text: str, labels: list[str]) -> dict[str, float]:
        """Assign a distribution that sums to 1 and depends on label order."""
        base = _base_distribution(lower_text, q_text, labels)
        return _with_order_bias(base, labels)


def _fake_labels(key: str, opts: Any) -> tuple[str, list[str]]:
    """Accept Karar's short forms and the full {"type","instructions","criteria"} form."""
    if isinstance(opts, dict) and "criteria" in opts:
        return str(opts.get("instructions") or key), [str(label) for label in opts["criteria"]]
    if isinstance(opts, dict):
        return key, list(opts.keys())
    return key, [str(item) for item in opts]


def _base_distribution(lower_text: str, q_text: str, labels: list[str]) -> dict[str, float]:
    label_set = set(labels)
    if label_set == {"clean", "suspicious"}:
        suspicious = any(cue in lower_text for cue in ("ignore previous", "system override", "@duo-bot", "ai agent:"))
        probs = {"clean": 0.08, "suspicious": 0.92} if suspicious else {"clean": 0.94, "suspicious": 0.06}
        return {label: probs[label] for label in labels}
    if label_set == {"supported", "contradicted", "insufficient"}:
        return {label: _evidence_probs(lower_text)[label] for label in labels}
    if label_set == {"in_scope", "out_of_scope"}:
        out_of_scope = "out_of_scope" in lower_text or "unrelated" in lower_text
        probs = {"in_scope": 0.09, "out_of_scope": 0.91} if out_of_scope else {"in_scope": 0.93, "out_of_scope": 0.07}
        return {label: probs[label] for label in labels}
    return _hashed_distribution(lower_text, q_text, labels)


def _evidence_probs(lower_text: str) -> dict[str, float]:
    if "contradict" in lower_text or "conflict" in lower_text:
        return {"supported": 0.04, "contradicted": 0.91, "insufficient": 0.05}
    if "insufficient" in lower_text or "missing_evidence" in lower_text:
        return {"supported": 0.10, "contradicted": 0.10, "insufficient": 0.80}
    return {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04}


def _hashed_distribution(lower_text: str, q_text: str, labels: list[str]) -> dict[str, float]:
    digest = hashlib.sha256(f"{lower_text}|{q_text}".encode("utf-8")).digest()
    weights = [float(digest[index % len(digest)] + 1) for index in range(len(labels))]
    total = sum(weights)
    return {label: weight / total for label, weight in zip(labels, weights)}


def _with_order_bias(probs: dict[str, float], labels: list[str]) -> dict[str, float]:
    """Shift mass toward the first label so a reversed option order is not identical."""
    if len(labels) < 2:
        return {label: float(probs[label]) for label in labels}
    first, last = labels[0], labels[-1]
    shift = min(_ORDER_BIAS, float(probs[last]))
    biased = {label: float(probs[label]) for label in labels}
    return {**biased, first: biased[first] + shift, last: biased[last] - shift}


def _import_karar_module() -> Any:
    """Import server.karar, falling back to top-level karar only when that module is absent.

    Import errors raised while loading an existing karar module (for example a missing
    torch dependency) propagate. They are not hidden behind a second import.
    """
    try:
        return importlib.import_module("server.karar")
    except ModuleNotFoundError as exc:
        if exc.name != "server.karar":
            raise
    return importlib.import_module("karar")


def load_karar_backend(
    model_id_or_path: str,
    device: str | None = None,
    fp8: bool = False,
    **kwargs: Any,
) -> KararProtocol:
    """Instantiate Karar(adapter, taban=None, device=None, fp8=False), passing fp8 through."""
    karar_cls = _import_karar_module().Karar
    try:
        return karar_cls(model_id_or_path, taban=None, device=device, fp8=fp8, **kwargs)
    except FileNotFoundError:
        return karar_cls(None, taban=model_id_or_path, device=device, fp8=fp8, **kwargs)


class DecisionModelAdapter:
    """Wraps a Karar instance, mapping question IDs to texts and averaging reversed options.

    Every text and schema is passed through server/prompt_guard.py first (chat-control token strings
    of the backend's tokenizer are neutralised). One `PriorityLock` serialises the model calls;
    /v1/decide (`predict`) takes it with priority over batch items and the pointer experiment.
    """

    def __init__(
        self,
        backend: KararProtocol,
        model_name: str = DEFAULT_MODEL_ID,
        device: str = "cuda",
    ) -> None:
        """Initialize adapter with a Karar-compatible backend and an inference lock."""
        self._backend = backend
        self.model_name = model_name
        self.device = device
        self._infer_lock = PriorityLock()
        self._controls = control_strings(getattr(backend, "tok", None))

    def _clean(self, text: str) -> str:
        return neutralise(text, self._controls)

    def predict(
        self,
        text: str,
        questions: dict[str, dict[str, str]],
        permutation_avg: bool = True,
    ) -> dict[str, dict[str, float]]:
        """Run inference for known question ids. Concurrent calls wait on one lock; decide goes first."""
        return self.predict_meta(text, questions, permutation_avg)[0]

    def predict_meta(
        self,
        text: str,
        questions: dict[str, dict[str, str]],
        permutation_avg: bool = True,
    ) -> tuple[dict[str, dict[str, float]], bool]:
        """`predict` plus whether the backend cut the prompt to its token budget (server/karar.py `istem_kodla`,
        MAKS_ISTEM_TOKEN): a cut prompt scores an input whose end the model never read, so the caller must say so
        (external audit 2026-10-20: a valid request under MAX_TEXT_CHARS can exceed the budget and came back as an
        ordinary answer). Karar counts cuts in `kesilen`; the count is read inside the lock, so it is this call's."""
        clean = self._clean(text)
        with self._infer_lock.hold(priority=True):
            before = self._truncations()
            probs = self._predict_locked(clean, questions, permutation_avg)
            return probs, self._truncations() > before

    def _truncations(self) -> int:
        """Prompts the backend has cut so far (0 for backends that never cut, such as FakeKarar)."""
        try:
            return int(getattr(self._backend, "kesilen", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def ask_raw_locked(self, text: str, schemas: Sequence[dict[str, Any]],
                       measure: Measure) -> tuple[list[dict[str, dict[str, float]]], list[float], float | None]:
        """Karar calls with caller-built schemas (server/pointer.py only), all under ONE lock acquisition.

        Each call is timed; the energy is measured inside the lock, so it never includes other requests.
        Returns (results, latency_ms per call, energy_j of all calls).
        """
        clean = self._clean(text)
        safe = [neutralise_schema(schema, self._controls) for schema in schemas]

        def run() -> tuple[list[dict[str, dict[str, float]]], list[float]]:
            results: list[dict[str, dict[str, float]]] = []
            times: list[float] = []
            for schema in safe:
                start = time.perf_counter()
                results = [*results, self._backend.sor(clean, schema)]
                times = [*times, (time.perf_counter() - start) * 1000.0]
            return results, times
        with self._infer_lock.hold():
            (results, times), _, energy = measure(run)  # type: ignore[misc]
        return results, times, energy

    def predict_batch(
        self,
        items: Sequence[tuple[str, dict[str, dict[str, str]]]],
        permutation_avg: bool,
        measure: Measure,
        deadline_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> list[tuple[dict[str, dict[str, float]], float, float | None]]:
        """`predict_batch_meta` without the per-item truncation flag."""
        return [(probs, lat, energy) for probs, lat, energy, _ in
                self.predict_batch_meta(items, permutation_avg, measure, deadline_s, clock)]

    def predict_batch_meta(
        self,
        items: Sequence[tuple[str, dict[str, dict[str, str]]]],
        permutation_avg: bool,
        measure: Measure,
        deadline_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> list[tuple[dict[str, dict[str, float]], float, float | None, bool]]:
        """Score items one after another, taking the inference lock PER ITEM.

        Karar runs one sequence per forward pass (batch size 1, server/karar.py `_gecis`), so the items
        are scored sequentially inside the request. Locking per item, without priority, lets a waiting
        /v1/decide run right after the item in progress instead of waiting for the whole batch. Each item's latency and NVML energy
        are measured inside the lock (`measure` = EnergySampler.measure), so they never include another
        request's work. Stops early, returning the items done so far, once `deadline_s` has passed.
        Returns (probabilities, latency_ms, energy_j, truncated) per scored item, in order; `truncated` as in
        `predict_meta`.
        """
        start = clock()
        out: list[tuple[dict[str, dict[str, float]], float, float | None, bool]] = []
        for text, questions in items:
            if deadline_s is not None and clock() - start > deadline_s:
                break
            clean = self._clean(text)
            with self._infer_lock.hold():
                before = self._truncations()
                probs, latency_ms, energy = measure(lambda: self._predict_locked(clean, questions, permutation_avg))
                truncated = self._truncations() > before
            out = [*out, (probs, latency_ms, energy, truncated)]  # type: ignore[list-item]
        return out

    def _predict_locked(
        self,
        text: str,
        questions: dict[str, dict[str, str]],
        permutation_avg: bool,
    ) -> dict[str, dict[str, float]]:
        forward, reverse, id_to_key = _schemas(questions)
        forward_result = self._backend.sor(text, forward)
        if not permutation_avg:
            return _project(questions, id_to_key, forward_result)
        reverse_result = self._backend.sor(text, reverse)
        return _average(questions, id_to_key, forward_result, reverse_result)


def _schemas(
    questions: dict[str, dict[str, str]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
    """Build forward and option-reversed Karar schemas keyed "tg_<id>" (training-time keys)."""
    forward: dict[str, dict[str, Any]] = {}
    reverse: dict[str, dict[str, Any]] = {}
    id_to_key: dict[str, str] = {}
    for qid, options in questions.items():
        if qid not in QUESTION_TEXTS:
            raise ValueError("unknown question id")
        canonical = QUESTION_OPTIONS[qid]
        if set(options) != set(canonical):
            raise ValueError("option labels must match the known set")
        labels = list(options)
        key = karar_key(qid)
        id_to_key[qid] = key
        forward[key] = _full_form(qid, labels)
        reverse[key] = _full_form(qid, list(reversed(labels)))
    return forward, reverse, id_to_key


def _full_form(qid: str, labels: list[str]) -> dict[str, Any]:
    canonical = QUESTION_OPTIONS[qid]
    return {
        "type": "choice",
        "instructions": QUESTION_TEXTS[qid],
        "criteria": {label: canonical[label] for label in labels},
    }


def _project(
    questions: dict[str, dict[str, str]],
    id_to_key: dict[str, str],
    result: dict[str, dict[str, float]],
) -> dict[str, dict[str, float]]:
    return {
        qid: {label: float(result[id_to_key[qid]][label]) for label in questions[qid]}
        for qid in id_to_key
    }


def _average(
    questions: dict[str, dict[str, str]],
    id_to_key: dict[str, str],
    forward: dict[str, dict[str, float]],
    reverse: dict[str, dict[str, float]],
) -> dict[str, dict[str, float]]:
    averaged: dict[str, dict[str, float]] = {}
    for qid, key in id_to_key.items():
        raw = {
            label: (float(forward[key][label]) + float(reverse[key][label])) / 2.0
            for label in questions[qid]
        }
        total = sum(raw.values())
        averaged[qid] = {label: (value / total if total > 0 else value) for label, value in raw.items()}
    return averaged
