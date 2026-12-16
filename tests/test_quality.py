"""Public inventory quality interfaces exercised without project data or dependencies."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sentier_quality import ef
from sentier_quality.contract import (
    Absence,
    ClaimAsEvidence,
    ContractError,
    Observation,
    Result,
    Verdict,
)
from sentier_quality.engine import Rules, RulesFile, combine, read_rules
from sentier_quality.gate import compare, pinned_links
from sentier_quality.reader import Reader
from sentier_quality.registry import Criterion, RegistrationError, Registry, prove
from sentier_quality.uncertainty import band_state, exchange_state


def policy():
    return {
        "about": "Test policy",
        "absent_charge": -0.1,
        "absent_charge_why": "Reward measured evidence",
        "evidence_floor": 0.5,
        "bands": [
            {"name": "high", "starts_at": 0.8},
            {"name": "middle", "starts_at": 0.4},
            {"name": "low", "starts_at": 0},
        ],
        "caps": {"warn": "middle", "fail": "low"},
        "gate": {"mean_drop": 0.05},
        "weights": {"count": 4, "coverage": 1},
    }


def quantity(count):
    verdict = Verdict.FAIL if count == 0 else Verdict.PASS
    return Result.measured(
        "count",
        verdict,
        1.0 if count else 0.0,
        "Count {found}, minimum {expected}.",
        (Observation("found", count, at="release:records"), Observation("expected", 1, at="rule:minimum")),
    )


class InventoryQualityTest(unittest.TestCase):
    def test_observations_claims_and_mutations(self):
        r = Reader(
            {"count": 8, "grade": "excellent"}, {}, default="records", claims={"grade": "self-reported"}
        )
        self.assertEqual(r.observe("count").source, "records:count")
        self.assertEqual(r.cite("grade"), "excellent")
        with self.assertRaises(ClaimAsEvidence):
            r.observe("grade")
        self.assertEqual(quantity(8).as_written()["observed"], {"found": 8, "expected": 1})
        with self.assertRaises(ContractError):
            Result.measured("x", Verdict.PASS, 1, "{a} and {b}", [Observation("a", 1, how="counted")] * 2)
        c = Criterion(
            "count",
            "Records",
            "release",
            "non-empty",
            "records",
            (Verdict.PASS, Verdict.FAIL),
            "detect missing records",
            quantity,
            lambda: 8,
            (("drop all", lambda n: 0),),
        )
        first, second = Registry(), Registry()
        first.register(c)
        self.assertEqual([ok for _, ok, _ in prove(c)], [True, True])
        self.assertFalse(second.all_of("release"))
        with self.assertRaises(RegistrationError):
            first.register(c)

    def test_policy_and_coverage(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "rules.json"
            raw = json.dumps(policy()).encode()
            path.write_bytes(raw)
            rules = read_rules(path, shown="rules.json")
        self.assertEqual(rules.sha256, hashlib.sha256(raw).hexdigest())
        missing = Result.absent("coverage", Absence.NO_EVIDENCE, "No evidence.")
        self.assertEqual(combine([quantity(1), missing], rules).mean, 0.78)
        self.assertEqual(combine([missing], rules).said, "not enough evidence")
        self.assertEqual(combine([], rules).said, "nothing to judge")
        capped = Result.measured(
            "coverage",
            Verdict.FAIL,
            1,
            "{a} / {b}",
            [Observation("a", 1, at="a"), Observation("b", 1, at="b")],
        )
        self.assertEqual(
            (combine([quantity(1), capped], rules).band, combine([quantity(1), capped], rules).mean),
            ("low", 1.0),
        )
        with self.assertRaises(ValueError):
            combine([quantity(1), quantity(1)], rules)
        with self.assertRaises(ValueError):
            RulesFile.model_validate({**policy(), "weights": {"count": float("nan")}})

    def test_gate_and_threshold(self):
        rules = Rules(RulesFile.model_validate(policy()), "rules", "a" * 64)

        def document(result, mean):
            return {
                "rules": {"sha256": rules.sha256},
                "links": [
                    {
                        "id": "id",
                        "item": "example",
                        "unit": "kg",
                        "said": "middle",
                        "standing": {"mean": mean},
                        "results": [result.as_written()],
                    }
                ],
            }

        prior = document(quantity(3), 0.8)
        baseline = {
            "schema": "v1",
            "rules_sha256": rules.sha256,
            "links": [{"id": "id", **pinned_links(prior)["id"]}],
        }

        def gate(report):
            return compare(
                report, baseline, schema="v1", order=rules.said_order, mean_drop=rules.held.gate.mean_drop
            )

        self.assertEqual(gate(document(quantity(1), 0.75)).code, 0)
        self.assertEqual(
            {f.kind for f in gate(document(quantity(0), 0.7)).findings}, {"new fail", "mean drop"}
        )
        self.assertEqual(
            gate(document(Result.absent("count", Absence.NO_EVIDENCE, "missing"), 0.8)).findings[0].kind,
            "evidence lost",
        )
        self.assertEqual(
            gate(document(Result.absent("count", Absence.INPUT_NOT_HERE, "missing input"), 0.8)).code, 3
        )
        self.assertEqual(gate({**prior, "rules": {"sha256": "different"}}).code, 3)

    def test_gate_refuses_ambiguous_or_unavailable_evidence(self):
        def row(value):
            return {"id": "example", "said": "low", "standing": {"mean": 0}, "results": [value.as_written()]}

        current = {"links": [row(quantity(1))], "rules": {"sha256": "a" * 64}}
        original = {
            "schema": "v1",
            "rules_sha256": "a" * 64,
            "links": [{"id": "example", **pinned_links(current)["example"]}],
        }

        def compare_to(baseline):
            return compare(current, baseline, order=("high", "low"), mean_drop=0.05, schema="v1")

        current["links"][0]["results"].insert(0, quantity(0).as_written())
        self.assertEqual(compare_to(original).code, 3)
        with self.assertRaisesRegex(ValueError, "Duplicate criterion"):
            pinned_links(current)
        current["links"] = [row(quantity(1))]
        original["links"][0]["answers"] = {"count": "absent:input_not_here"}
        self.assertEqual(compare_to(original).code, 3)
        current["links"] = [row(Result.absent("count", Absence.INPUT_NOT_HERE, "The input was unavailable."))]
        with self.assertRaisesRegex(ValueError, "unavailable"):
            pinned_links(current)

    def test_gate_requires_a_rules_identity_in_both_editions(self):
        for missing in ({}, {"sha256": None}, {"sha256": ""}, {"sha256": "unknown"}):
            current = {"rules": missing, "links": []}
            baseline = {"schema": "v1", "links": []}
            result = compare(current, baseline, order=("low",), mean_drop=0.05, schema="v1")
            self.assertEqual(result.code, 3)
            with self.assertRaisesRegex(ValueError, "digest"):
                pinned_links(current)

    # the review of sentier-diagnostics #49 (16 December 2026), points B1 to B3
    def _gate_case(self):
        rules = Rules(RulesFile.model_validate(policy()), "rules", "a" * 64)

        def document(result, **link):
            row = {"id": "id", "said": "middle", "standing": {"mean": 0.5}, "results": [result.as_written()]}
            return {"schema": "q1", "rules": {"sha256": rules.sha256}, "links": [{**row, **link}]}

        def gate(report, baseline, **more):
            return compare(report, baseline, schema="v1", order=rules.said_order, mean_drop=0.05, **more)

        def pinned(report):
            return {"schema": "v1", "rules_sha256": rules.sha256,
                    "links": [{"id": "id", **pinned_links(report)["id"]}]}

        return document, gate, pinned

    def test_gate_says_a_measured_criterion_that_no_longer_applies(self):
        document, gate, pinned = self._gate_case()
        for was in (quantity(0), quantity(3)):  # a fail, and a pass
            baseline = pinned(document(was, item="example", unit="kg"))
            now = document(Result.not_applicable("count", "Outside the scope of this link."), item="example", unit="kg")
            findings = gate(now, baseline).findings
            self.assertEqual([(f.kind, f.said) for f in findings],
                             [("evidence lost", f"count: {was.verdict.value} -> not applicable")])
            self.assertEqual(gate(now, baseline).code, 1)
        # a criterion that did not apply then and does not apply now says nothing
        out = document(Result.not_applicable("count", "Outside the scope of this link."), item="example", unit="kg")
        self.assertEqual(gate(out, pinned(out)).code, 0)

    def test_gate_names_a_link_without_item_or_unit_by_its_id_and_never_raises(self):
        document, gate, pinned = self._gate_case()
        baseline = pinned(document(quantity(3)))
        result = gate(document(quantity(0)), baseline)  # a new fail on a link with neither
        self.assertEqual([(f.kind, f.item, f.unit) for f in result.findings], [("new fail", "id", "")])
        self.assertEqual(result.findings[0].line(), "new fail: id: count: pass -> fail")
        named = gate(document(quantity(0), item="example", unit="kg"), baseline).findings[0]
        self.assertEqual(named.line(), "new fail: example per kg: count: pass -> fail")

    def test_gate_refuses_a_quality_file_of_another_schema_when_it_is_named(self):
        document, gate, pinned = self._gate_case()
        now = document(quantity(3), item="example", unit="kg")
        baseline = pinned(now)
        self.assertEqual(gate(now, baseline, quality_schema="q1").code, 0)
        for other in ({**now, "schema": "q2"}, {k: v for k, v in now.items() if k != "schema"}):
            result = gate(other, baseline, quality_schema="q1")
            self.assertEqual(result.code, 3)
            self.assertIn("q1", result.not_compared[0])
        # unnamed, as the callers of sentier-diagnostics 09e2c4f call it: not checked
        self.assertEqual(gate({**now, "schema": "q2"}, baseline).code, 0)

    def test_representativeness(self):
        for args, expected in [
            ((0, 0, 0), 1),
            ((0, 0, None), 2),
            ((None, 0, 0), 3),
            ((0, 2, 0), 3),
            ((2, 0, 0), 4),
            ((None, None, 3), 5),
            ((None, None, 1), None),
        ]:
            self.assertEqual(
                ef.representativeness(technology=args[0], geography=args[1], time=args[2]), expected
            )
        for age, expected in [(0, 1), (1, 2), (2, 2), (3, 3), (12, 5)]:
            self.assertEqual(
                ef.representativeness(technology=0, geography=0, time=0, years_past_validity=age), expected
            )
        for years, past in [(5, 4), (7, 2), (10, 0), (None, 0)]:
            self.assertEqual(ef.years_past_validity(2017, years, year=2026), past)
        self.assertIsNone(ef.years_past_validity(None, 7, year=2026))
        self.assertIsNone(ef.connection_from_basis(None, year_asked=True))
        self.assertEqual(ef.connection_from_basis({}, year_asked=False), 2.0)
        self.assertEqual(ef.connection_from_basis({"variant": "dropped_variant"}, year_asked=True), 4.0)
        self.assertIsNone(ef.connection_from_basis({"variant": "unrecognised"}, year_asked=True))

    def test_precision_and_record_scope(self):
        for method, spread, n, expected in [
            (5, None, None, 5),
            (1, "measured", None, 3),
            (1, "modeled", 1, 4),
            (1, "estimated_default", None, 4),
            (1, None, None, None),
            (3, "published", 30, None),
        ]:
            self.assertEqual(
                ef.inventory_precision(method_tier=method, spread_tier=spread, sample_size=n), expected
            )
        self.assertEqual(ef.included_rating(["non_ef_modelling", None], unresolved=True), 5)
        self.assertIsNone(ef.included_rating(["ilcd_el_ef3", "undeclared"]))
        self.assertEqual(ef.included_rating(["ilcd_el_ef4", "own_model", "ilcd_el_ef3"]), 4)
        for ratings, answer in [
            ({}, "not_applicable"),
            ({"inventory_precision": None}, "absent"),
            ({"connection_representativeness": 3}, "pass"),
            ({"inventory_precision": 4}, "warn"),
            ({"inventory_precision": 5, "inventory_representativeness": None}, "fail"),
            ({"inventory_precision": 4, "inventory_representativeness": None}, "absent"),
        ]:
            self.assertEqual(ef.own_quality(ratings).said, answer)
        with self.assertRaises(ValueError):
            ef.own_quality({"included_datasets": 5})

    def test_exchange_bands(self):
        for (amount, lo, hi), state in [
            ((0, None, None), "zero_amount"),
            ((2, None, None), "missing"),
            ((2, 1, 3), "ok"),
            ((-1, -3, 0), "ok"),
            ((2, 3, 4), "excludes_amount"),
            ((-2, -1, 1), "unconvertible"),
            ((1, 2, 2), "unconvertible"),
            ((None, None, None), "invalid_amount"),
            ((2, 1, float("inf")), "unconvertible"),
        ]:
            self.assertEqual(band_state({"amount": amount, "amount_p5": lo, "amount_p95": hi}), state)
        self.assertEqual(
            exchange_state({"amount": 2, "provenance": {"uncertainty": {"min": 1, "max": 3}}}),
            "missing, range in provenance.uncertainty contains the amount",
        )
