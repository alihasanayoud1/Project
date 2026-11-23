"""Prompt priority: over the token limit, user-model items and entity facts
go one by one, the lowest priority first (core/managers/prompt_priority.py)."""

from unittest import mock

from django.test import SimpleTestCase

from aiflow.core.managers.prompt_priority import (
    PINNED_PRIORITY,
    PROTECTED_PRIORITY,
    PriorityRules,
    entities_without,
    entity_priority,
    item_priority,
    model_without,
    prompt_units,
)


def _item(item_id, type_="observation", **extra):
    return {"item_id": item_id, "type": type_, "text": f"item {item_id}", "status": "supported",
            "certainty": 0.5, "weight": 1.0, **extra}


class ItemPriorityTest(SimpleTestCase):
    def test_defaults_follow_the_section(self):
        validated_goal = item_priority(_item(1, "goal_state", certainty=1.0), "validated")
        validated = item_priority(_item(2, certainty=1.0), "validated")
        loop = item_priority(_item(3, "open_loop"), "open_loops")
        provisional = item_priority(_item(4), "provisional")
        profile = item_priority(_item(5), "profile")
        gap = item_priority({"item_id": None, "type": "gap", "text": "x"}, "unknown")
        self.assertGreater(validated_goal, PROTECTED_PRIORITY)
        self.assertTrue(validated_goal > validated > loop > provisional > profile > gap)

    def test_rule_for_all_users_wins(self):
        rules = PriorityRules([{"kind": "item", "section": "", "match": "goal_state", "priority": 5}])
        self.assertEqual(item_priority(_item(1, "goal_state"), "validated", rules=rules), 5)
        self.assertEqual(item_priority(_item(2, "goal_state"), "provisional", rules=rules), 5)
        # Other types keep their default.
        self.assertGreater(item_priority(_item(3), "validated", rules=rules), 5)

    def test_most_specific_rule_wins(self):
        rules = PriorityRules([
            {"kind": "item", "section": "", "match": "hypothesis", "priority": 20},
            {"kind": "item", "section": "", "match": "profile_*", "priority": 30},
            {"kind": "item", "section": "", "match": "profile_hexaco_e_anxiety", "priority": 40},
            {"kind": "item", "section": "validated", "match": "hypothesis", "priority": 90},
        ])
        item = _item(1, "hypothesis", key="profile_hexaco_e_anxiety", domain="profile_trait")
        self.assertEqual(item_priority(item, "profile", rules=rules), 40)
        self.assertEqual(item_priority(_item(2, "hypothesis", key="profile_x"), "profile", rules=rules), 30)
        self.assertEqual(item_priority(_item(3, "hypothesis", key="other"), "provisional", rules=rules), 20)
        self.assertEqual(item_priority(_item(4, "hypothesis", key="other"), "validated", rules=rules), 90)

    def test_goal_challenge_category_matches_its_prefix(self):
        rules = PriorityRules([{"kind": "item", "section": "", "match": "goal_challenge", "priority": 15}])
        item = _item(1, "goal_challenge.explicitGoals", key="goals.explicitGoals")
        self.assertEqual(item_priority(item, "provisional", rules=rules), 15)

    def test_opening_thread_is_pinned(self):
        rules = PriorityRules([{"kind": "item", "section": "", "match": "open_loop", "priority": 1}])
        self.assertEqual(item_priority(_item(7, "open_loop"), "open_loops", {7}, rules), PINNED_PRIORITY)
        # A gap of that goal shares its item_id but is not the thread.
        gap = {"item_id": 7, "type": "gap", "text": "Point A"}
        self.assertLess(item_priority(gap, "unknown", {7}), PINNED_PRIORITY)

    def test_faded_and_uncertain_items_rank_lower(self):
        fresh = item_priority(_item(1, weight=1.0), "provisional")
        faded = item_priority(_item(1, weight=0.3), "provisional")
        unsure = item_priority(_item(1, certainty=0.2), "provisional")
        self.assertLess(faded, fresh)
        self.assertLess(unsure, fresh)


class EntityPriorityTest(SimpleTestCase):
    def test_rule_then_tier(self):
        rules = PriorityRules([
            {"kind": "entity", "section": "", "match": "current", "priority": 12},
            {"kind": "entity", "section": "", "match": "current.projects", "priority": 70},
        ])
        self.assertEqual(entity_priority("current.stressors", rules), 12)   # the category
        self.assertEqual(entity_priority("current.projects", rules), 70)    # the exact path
        self.assertEqual(entity_priority("currentness.x", rules), entity_priority("currentness.x"))
        fixed, static, dynamic = (entity_priority(p) for p in ("identity.preferred_name", "professional.job", "current.projects"))
        self.assertTrue(fixed > static > dynamic)

    def test_entities_without_prunes_empty_parents(self):
        entities = {"identity": {"preferred_name": "Sara"}, "professional": {"job": "nurse"}}
        pruned = entities_without(entities, {"entity:professional.job"})
        self.assertEqual(pruned, {"identity": {"preferred_name": "Sara"}})
        self.assertIn("professional", entities)  # the input is not changed


class PromptUnitsTest(SimpleTestCase):
    def test_lowest_first_and_model_without(self):
        model = {
            "validated": [_item(1, "goal_state", certainty=1.0)],
            "provisional": [_item(2), _item(3, key="low.one")],
            "unknown": [{"item_id": None, "type": "gap", "text": "gap"}],
            "rejected": [_item(9)],
        }
        rules = PriorityRules([
            {"kind": "item", "section": "", "match": "low.one", "priority": 1},
            {"kind": "block", "section": "", "match": "enneagram", "priority": 99},
        ])
        units = prompt_units(model, {"identity": {"preferred_name": "Sara"}}, blocks=["enneagram"], rules=rules)
        self.assertEqual(units[0].id, "item:provisional:1")         # rule priority 1
        self.assertEqual(units[-1].id, "block:enneagram")           # rule priority 99
        self.assertNotIn("item:rejected:0", [u.id for u in units])  # never in the prompt anyway
        self.assertIn("entity:identity.preferred_name", [u.id for u in units])
        self.assertIn("block:enneagram", [u.id for u in units])
        priorities = [u.priority for u in units]
        self.assertEqual(priorities, sorted(priorities))
        kept = model_without(model, {"item:provisional:1"})
        self.assertEqual([i["item_id"] for i in kept["provisional"]], [2])
        self.assertEqual(len(model["provisional"]), 2)


class BuildPromptTrimTest(SimpleTestCase):
    """_build_prompt drops the low-priority units only as far as needed."""

    def _build(self, limit, session_context, entities):
        from aiflow.workflow.agents.realtime import general_agent

        report = {}
        # gRPC: the limit is the MAX_PROMPT_TOKENS constant.
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", limit):
            prompt = general_agent._build_prompt(
                "1", "s1", user_entities=entities, session_context=session_context,
                reduction_report=report, skip_welcome=True,
            )
        return prompt, report

    def _context(self, patterns=range(2, 8)):
        filler = "word " * 2000
        return {
            "model": {
                "validated": [_item(1, "goal_state", certainty=1.0, text="GOAL_KEEP " + filler)],
                "provisional": [_item(i, text=f"PATTERN_{i} " + filler) for i in patterns],
                "open_loops": [], "profile": [], "unknown": [], "rejected": [],
            },
            "opening": {},
        }

    def test_trims_lowest_first_and_only_as_needed(self):
        from aiflow.workflow.agents.realtime import general_agent

        # MAX_PROMPT_TOKENS <= 0 means no limit: the whole prompt.
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", 0):
            base = general_agent._build_prompt("1", "s1", session_context=self._context(patterns=()),
                                               skip_welcome=True, user_entities={})
        # Room for the goal and about two and a half of the six patterns.
        prompt, report = self._build(general_agent._count_tokens(base) + 5000, self._context(), {})
        self.assertIn("GOAL_KEEP", prompt)
        steps = [s for s in report["steps"] if s["reason"].startswith("trim_by_priority")]
        self.assertTrue(steps)
        self.assertLess(steps[0]["max_removed_priority"], PROTECTED_PRIORITY)
        kept = [i for i in range(2, 8) if f"PATTERN_{i} " in prompt]
        self.assertTrue(0 < len(kept) < 6)


class CatalogTest(SimpleTestCase):
    """The seeded UserDataDefinition catalog changes nothing until edited."""

    def test_seeded_catalog_gives_the_code_defaults(self):
        import itertools

        from aiflow.core.database.user_data_definitions import default_definitions
        from aiflow.core.managers.prompt_priority import BLOCK_PRIORITY, PROMPT_BUCKETS
        from aiflow.workflow import entity_schema

        definitions = default_definitions()
        rules = PriorityRules(definitions)
        for row in definitions:
            self.assertTrue(row["description"], row["match"])
            self.assertIn("data_type" if row["kind"] != "block" else "source", row["metadata"])
        types = ("goal_state", "observation", "hypothesis", "open_loop", "goal_challenge.explicitGoals", "gap")
        for bucket, type_, certainty, weight in itertools.product(PROMPT_BUCKETS, types, (0.2, 1.0), (0.3, 1.0)):
            item = _item(1, type_, certainty=certainty, weight=weight, key="k")
            self.assertEqual(item_priority(item, bucket), item_priority(item, bucket, rules=rules))
        for category, fields in entity_schema.SCHEMA.items():
            for name in fields:
                path = f"{category}.{name}"
                self.assertEqual(entity_priority(path), entity_priority(path, rules), path)
        for name, priority in BLOCK_PRIORITY.items():
            self.assertEqual(prompt_units({}, {}, blocks=[name], rules=rules)[0].priority, priority)


class BuildPromptEntitiesTrimTest(SimpleTestCase):
    """gRPC: entity facts are trimmed in the same priority order, and the
    report says what went."""

    def test_dynamic_facts_go_before_fixed_ones(self):
        from aiflow.workflow.agents.realtime import general_agent

        filler = "word " * 1500
        entities = {
            "identity": {"birth_year": 1990, "nationality": "FIXED_KEEP " + filler},
            "current": {"projects": "DYNAMIC_GO " + filler},
        }
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", 0):
            full = general_agent._build_prompt("1", "s1", session_context={}, skip_welcome=True,
                                               user_entities=entities)
        report = {}
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", general_agent._count_tokens(full) - 500):
            prompt = general_agent._build_prompt("1", "s1", session_context={}, skip_welcome=True,
                                                 user_entities=entities, reduction_report=report)
        self.assertIn("FIXED_KEEP", prompt)
        self.assertNotIn("DYNAMIC_GO", prompt)
        self.assertTrue(report["reduced"])
        self.assertIn("user_entities", report["removed_data"])


class TextModalityLimitTest(SimpleTestCase):
    """gRPC sessions are text: the text-channel prompt is counted before any
    cut, so the final prompt never goes over MAX_PROMPT_TOKENS."""

    def test_final_text_prompt_stays_within_the_limit(self):
        from aiflow.workflow.agents.realtime import general_agent

        context = {"model": {"provisional": [
            _item(i, text=f"pattern {i} " + "word " * 60) for i in range(8)
        ], "unknown": [], "validated": [], "open_loops": [], "profile": []}, "opening": {}}
        entities = {"current": {name: "word " * 80 for name in ("projects", "stressors", "challenges")}}
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", 0):
            full = general_agent._count_tokens(general_agent.build_prompt(
                "1", "s1", session_context=context, user_entities=entities, modality="text"))
        for cut in (40, 120, 300, 600):
            limit = full - cut
            report = {}
            with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", limit):
                prompt = general_agent.build_prompt(
                    "1", "s1", session_context=context, user_entities=entities,
                    modality="text", reduction_report=report)
            self.assertLessEqual(general_agent._count_tokens(prompt), limit, f"cut={cut}")
            self.assertTrue(prompt.startswith(general_agent.apply_text_modality("").strip()[:40]))
            self.assertEqual(report["final_tokens"], general_agent._count_tokens(prompt))
