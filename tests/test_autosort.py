import io
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import autosort as a  # noqa: E402


def make_cfg(root, **then):
    shows = root / "shows"
    shows.mkdir(exist_ok=True)
    t = {"method": "auto", "seasons": "create", "llm": {"model": "m"}, **then}
    cat = {"action": "move", "destination": str(shows), "then": t, "description": "tv"}
    cfg = {"model": "jev-latest", "instructions": "?", "confidence_threshold": 0.6,
           "categories": {"show": cat}, "fallback": {"action": "leave"}}
    a.validate_then("show", cat)
    return cfg, cat, shows


def touch(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    return p


class Names(unittest.TestCase):
    def test_norm_title(self):
        for name, want in [
            ("The.Bear.S03E02.1080p.WEB.mkv", "the bear"),
            ("The Bear (2022)", "the bear"),
            ("[SubsPlease] Attack on Titan - 05 (1080p).mkv", "attack on titan"),
            ("Doctor.Who.2005.S14E01.mkv", "doctor who"),
            ("1923.S01E01.mkv", "1923"),
        ]:
            self.assertEqual(a.norm_title(name), want, name)

    def test_season_number(self):
        self.assertEqual(a.season_number("The.Bear.S03E07.mkv"), 3)
        self.assertEqual(a.season_number("Show 2x05.mkv"), 2)
        self.assertIsNone(a.season_number("Show.S03.1080p"))
        self.assertIsNone(a.season_number("[Grp] Show - 05.mkv"))

    def test_clean_folder_name(self):
        self.assertEqual(a.clean_folder_name("Star Trek: Picard (2020)"), "Star Trek Picard (2020)")
        for bad in ["../x", "a/b", "a\\b", "..", ".hidden", "", None, "x" * 200]:
            self.assertIsNone(a.clean_folder_name(bad), bad)


class Local(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def folders(self, *names):
        for n in names:
            (self.tmp / n).mkdir()
        return a.list_subfolders(self.tmp)

    def test_match_and_typo(self):
        f = self.folders("The Bear (2022)", "Severance")
        self.assertEqual(a.match_local(f, "The.Bear.S03E01.mkv").name, "The Bear (2022)")
        self.assertEqual(a.match_local(f, "Severence.S01E03.mkv").name, "Severance")
        self.assertIsNone(a.match_local(f, "Brand.New.Show.S01E01.mkv"))

    def test_short_titles_are_exact_only(self):
        f = self.folders("Bone")
        self.assertIsNone(a.match_local(f, "Bones.S01E01.mkv"))

    def test_year_disambiguates(self):
        f = self.folders("Doctor Who (1963)", "Doctor Who (2005)")
        self.assertEqual(a.match_local(f, "Doctor.Who.2005.S14E01.mkv").name, "Doctor Who (2005)")
        self.assertIsNone(a.match_local(f, "Doctor.Who.S14E01.mkv"))


class Seasons(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.t = {"seasons": "create", "season_format": "Season {n:02d}"}

    def test_existing_season(self):
        (self.tmp / "Season 03").mkdir()
        self.assertEqual(a.season_target(self.tmp, Path("X.S03E07.mkv"), self.t), self.tmp / "Season 03")

    def test_new_season_copies_style(self):
        (self.tmp / "Season 1").mkdir()
        self.assertEqual(a.season_target(self.tmp, Path("X.S02E01.mkv"), self.t).name, "Season 2")
        for d in self.tmp.iterdir():
            d.rmdir()
        (self.tmp / "S01").mkdir()
        self.assertEqual(a.season_target(self.tmp, Path("X.S10E01.mkv"), self.t).name, "S10")

    def test_empty_show_uses_format(self):
        self.assertEqual(a.season_target(self.tmp, Path("X.S02E01.mkv"), self.t).name, "Season 02")

    def test_flat_show_stays_flat(self):
        touch(self.tmp, "X.S01E01.mkv")
        self.assertEqual(a.season_target(self.tmp, Path("X.S02E01.mkv"), self.t), self.tmp)

    def test_existing_mode_never_creates(self):
        self.t["seasons"] = "existing"
        self.assertEqual(a.season_target(self.tmp, Path("X.S02E01.mkv"), self.t), self.tmp)


def chat(answer):
    import json
    return {"choices": [{"message": {"content": json.dumps(answer)}}]}


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.watch = self.tmp / "watch"
        self.watch.mkdir()
        os.environ["LLM_API_KEY"] = "k"
        os.environ.pop("LLM_ENDPOINT", None)

    def run_item(self, cfg, name, http):
        p = touch(self.watch, name)
        with mock.patch.object(a, "http_json", side_effect=http):
            a.process(cfg, "jevkey", p, dry_run=False)

    @staticmethod
    def jev_step1(url, body, headers, label):
        return {"answers": {"kind": {"choice": "show", "confidence": 0.95}}}

    def test_episode_into_existing_season_no_extra_calls(self):
        cfg, _, shows = make_cfg(self.tmp)
        (shows / "The Bear (2022)" / "Season 03").mkdir(parents=True)
        calls = []

        def http(*args):
            calls.append(args[3])
            return self.jev_step1(*args)
        self.run_item(cfg, "The.Bear.S03E07.1080p.mkv", http)
        self.assertTrue((shows / "The Bear (2022)" / "Season 03" / "The.Bear.S03E07.1080p.mkv").exists())
        self.assertEqual(calls, ["Jev"])  # only step 1 hit the network

    def test_jev_picks_folder_for_odd_name(self):
        cfg, _, shows = make_cfg(self.tmp, seasons="existing")
        (shows / "Attack on Titan").mkdir()

        def http(url, body, headers, label):
            if "NONE" in str(body) or "(none of these)" in str(body.get("questions")):
                return {"answers": {"kind": {"choice": "Attack on Titan", "confidence": 0.9}}}
            return self.jev_step1(url, body, headers, label)
        self.run_item(cfg, "Shingeki.no.Kyojin.S04E01.mkv", http)
        self.assertTrue((shows / "Attack on Titan" / "Shingeki.no.Kyojin.S04E01.mkv").exists())

    def test_llm_creates_folder_and_season(self):
        cfg, _, shows = make_cfg(self.tmp, create_missing=True)
        (shows / "The Bear (2022)").mkdir()

        def http(url, body, headers, label):
            if label == "Jev" and "kind" in body["questions"] and "(none of these)" in body["questions"]["kind"]["criteria"]:
                return {"answers": {"kind": {"choice": "(none of these)", "confidence": 0.9}}}
            if label == "Jev":
                return self.jev_step1(url, body, headers, label)
            return chat({"folder": None, "new_folder": "Severance (2022)", "confidence": 0.95})
        self.run_item(cfg, "Severance.S01E01.mkv", http)
        self.assertTrue((shows / "Severance (2022)" / "Season 01" / "Severance.S01E01.mkv").exists())

    def test_llm_path_traversal_and_low_confidence_ignored(self):
        for answer in [
            {"folder": None, "new_folder": "../../etc", "confidence": 0.99},
            {"folder": None, "new_folder": "Fine Show", "confidence": 0.2},
            {"folder": "Not There", "new_folder": None, "confidence": 0.99},
        ]:
            tmp = Path(tempfile.mkdtemp())
            self.tmp = tmp
            cfg, _, shows = make_cfg(tmp, create_missing=True, method="llm")
            (shows / "Other").mkdir()
            (tmp / "watch").mkdir()
            self.watch = tmp / "watch"

            def http(url, body, headers, label, answer=answer):
                if label == "Jev":
                    return self.jev_step1(url, body, headers, label)
                return chat(answer)
            self.run_item(cfg, "Some.Show.S01E01.mkv", http)
            self.assertTrue((shows / "Some.Show.S01E01.mkv").exists(), answer)
            self.assertEqual(sorted(d.name for d in shows.iterdir() if d.is_dir()), ["Other"])

    def test_step2_failure_falls_back_to_destination(self):
        cfg, _, shows = make_cfg(self.tmp, method="llm", create_missing=True)

        def http(url, body, headers, label):
            if label == "Jev":
                return self.jev_step1(url, body, headers, label)
            raise RuntimeError("boom")
        self.run_item(cfg, "X.S01E01.mkv", http)
        self.assertTrue((shows / "X.S01E01.mkv").exists())

    def test_endpoint_and_fenced_json(self):
        cfg, _, shows = make_cfg(self.tmp, method="llm", create_missing=True)
        os.environ["LLM_ENDPOINT"] = "http://localhost:11434/v1/"
        seen = {}

        def http(url, body, headers, label):
            if label == "Jev":
                return self.jev_step1(url, body, headers, label)
            seen.update(url=url, auth=headers["Authorization"])
            reply = 'Sure!\n```json\n{"folder": null, "new_folder": "New One", "confidence": 0.9}\n```'
            return {"choices": [{"message": {"content": reply}}]}
        self.run_item(cfg, "New.One.S01E01.mkv", http)
        self.assertEqual(seen, {"url": "http://localhost:11434/v1/chat/completions", "auth": "Bearer k"})
        self.assertTrue((shows / "New One" / "Season 01" / "New.One.S01E01.mkv").exists())

    def test_llm_url(self):
        for env, want in [(None, "https://api.openai.com/v1/chat/completions"),
                          ("https://x.test/v1", "https://x.test/v1/chat/completions"),
                          ("https://x.test/v1/chat/completions", "https://x.test/v1/chat/completions")]:
            os.environ.pop("LLM_ENDPOINT", None)
            if env:
                os.environ["LLM_ENDPOINT"] = env
            self.assertEqual(a.llm_url(), want)
        os.environ.pop("LLM_ENDPOINT", None)


class Validation(unittest.TestCase):
    def check(self, **c):
        c = {"action": "move", "destination": "/x", **c}
        a.validate_then("show", c)
        return c["then"]

    def test_defaults(self):
        t = self.check(then={})
        self.assertEqual(t["_chain"], ["local", "jev"])  # no llm.model: llm step off
        self.assertEqual(self.check(then={"llm": {"model": "m"}})["_chain"], ["local", "jev", "llm"])
        self.assertIs(t["seasons"], False)

    def test_seasons_true_means_create(self):
        self.assertEqual(self.check(then={"seasons": True})["seasons"], "create")

    def test_errors(self):
        self.check(then={"method": "local"})  # llm.model only needed when the llm step can run
        for then in [{"method": "x"}, {"seasons": "maybe"}, {"create_missing": True, "method": "local"},
                     {"create_missing": True}, {"method": "llm"}, {"season_format": "Season {x}"}]:
            with self.assertRaises(ValueError, msg=then):
                self.check(then=then)
        with self.assertRaises(ValueError):
            self.check(then={}, action="leave", destination=None)


class Nested(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.watch = self.tmp / "watch"
        self.watch.mkdir()
        self.docs = self.tmp / "docs"
        os.environ["LLM_API_KEY"] = "k"

    def cfg(self, then):
        cat = {"action": "move", "destination": str(self.docs), "then": then, "description": "d"}
        a.validate_then("document", cat)
        return {"model": "j", "instructions": "?", "confidence_threshold": 0.6,
                "categories": {"document": cat}, "fallback": {"action": "leave"}}

    def run_item(self, cfg, name, picks, llm=None):
        """picks: folder name Jev chooses at each level, in order ('(none of these)' to stop)."""
        p = touch(self.watch, name)
        picks = list(picks)

        def http(url, body, headers, label):
            if label == "Jev":
                crit = body["questions"]["kind"]["criteria"]
                if "document" in crit:
                    return {"answers": {"kind": {"choice": "document", "confidence": 0.99}}}
                return {"answers": {"kind": {"choice": picks.pop(0), "confidence": 0.95}}}
            return chat(llm.pop(0))
        with mock.patch.object(a, "http_json", side_effect=http):
            a.process(cfg, "k", p, dry_run=False)
        return p.name

    def test_two_levels(self):
        (self.docs / "2025" / "Invoices").mkdir(parents=True)
        (self.docs / "2025" / "Contracts").mkdir()
        cfg = self.cfg({"method": "jev", "then": {"method": "jev"}})
        self.run_item(cfg, "inv-march.pdf", ["2025", "Invoices"])
        self.assertTrue((self.docs / "2025" / "Invoices" / "inv-march.pdf").exists())

    def test_stops_when_a_level_finds_nothing(self):
        (self.docs / "2025" / "Invoices").mkdir(parents=True)
        cfg = self.cfg({"method": "jev", "then": {"method": "jev"}})
        self.run_item(cfg, "misc.pdf", ["2025", "(none of these)"])
        self.assertTrue((self.docs / "2025" / "misc.pdf").exists())

    def test_three_levels_with_seasons_on_the_middle_one(self):
        (self.docs / "Show" / "Season 02" / "Extras").mkdir(parents=True)
        cfg = self.cfg({"method": "local", "seasons": "existing", "then": {"method": "jev"}})
        self.run_item(cfg, "Show.S02E01.mkv", ["Extras"])
        self.assertTrue((self.docs / "Show" / "Season 02" / "Extras" / "Show.S02E01.mkv").exists())

    def test_create_only_where_enabled_and_llm_inherited(self):
        (self.docs / "2025").mkdir(parents=True)
        cfg = self.cfg({"method": "jev", "llm": {"model": "m"},
                        "then": {"method": "llm", "create_missing": True}})
        inner = cfg["categories"]["document"]["then"]["then"]
        self.assertEqual(inner["llm"]["model"], "m")
        self.run_item(cfg, "inv.pdf", ["2025"], llm=[{"folder": None, "new_folder": "Invoices", "confidence": 0.9}])
        self.assertTrue((self.docs / "2025" / "Invoices" / "inv.pdf").exists())

    def test_depth_limit(self):
        def chain(n):
            t = {"method": "local"}
            for _ in range(n - 1):
                t = {"method": "local", "then": t}
            return t
        c = {"action": "move", "destination": "/x", "then": chain(10)}
        a.validate_then("d", c)                      # 10 is the default limit
        with self.assertRaises(ValueError):
            a.validate_then("d", {"action": "move", "destination": "/x", "then": chain(11)})
        a.validate_then("d", {"action": "move", "destination": "/x", "then": chain(15)}, 15)

    def test_max_then_depth_setting(self):
        f = self.tmp / "c.yml"
        base = "categories:\n  x: {description: d, destination: /x}\n"
        for val, ok in [(15, True), (16, False), (0, False), ('"a"', False)]:
            f.write_text(f"max_then_depth: {val}\n" + base)
            if ok:
                a.load_config(f)
            else:
                with self.assertRaises(ValueError):
                    a.load_config(f)

    def test_nested_errors_name_the_level(self):
        with self.assertRaisesRegex(ValueError, r"d\.then\.then\.method"):
            a.validate_then("d", {"action": "move", "destination": "/x", "then": {"then": {"method": "bad"}}})
        with self.assertRaisesRegex(ValueError, r"d\.then\.then must be a mapping"):
            a.validate_then("d", {"action": "move", "destination": "/x", "then": {"then": "x"}})


class Logging(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.environ.pop("LOG_LEVEL", None)
        os.environ["LLM_API_KEY"] = "k"
        patcher = mock.patch("sys.stderr", io.StringIO())   # keep the console handler quiet
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.reset)

    def reset(self):
        a.setup_logging({"logging": {"level": "INFO", "format": "text", "max_size_mb": 5, "backups": 3}})
        logging.getLogger().setLevel(logging.WARNING)

    def lg(self, **kw):
        cfg = {"logging": kw}
        a.validate_logging(cfg)
        return cfg

    def test_defaults_and_validation(self):
        lg = self.lg()["logging"]
        self.assertEqual((lg["level"], lg["format"], lg["max_size_mb"], lg["backups"]), ("INFO", "text", 5, 3))
        self.assertEqual(self.lg(level="debug")["logging"]["level"], "DEBUG")
        for bad in [{"level": "LOUD"}, {"format": "xml"}, {"max_size_mb": 0}, {"backups": -1}, {"file": 3}, {"journal": []}]:
            with self.assertRaises(ValueError, msg=bad):
                self.lg(**bad)
        with self.assertRaises(ValueError):
            cfg = {"logging": "x"}
            a.validate_logging(cfg)

    def test_file_text_and_json(self):
        for fmt in ("text", "json"):
            f = self.tmp / fmt / "app.log"
            a.setup_logging(self.lg(file=str(f), format=fmt, level="INFO"))
            a.log.info("hello %s", "world")
            a.log.debug("hidden")
            for h in logging.getLogger().handlers:
                h.flush()
            lines = f.read_text().strip().splitlines()
            self.assertEqual(len(lines), 1)
            if fmt == "json":
                rec = json.loads(lines[0])
                self.assertEqual((rec["level"], rec["msg"]), ("INFO", "hello world"))
                self.assertIn("time", rec)
            else:
                self.assertTrue(lines[0].endswith("INFO hello world"))

    def test_env_overrides_level(self):
        f = self.tmp / "a.log"
        os.environ["LOG_LEVEL"] = "DEBUG"
        try:
            a.setup_logging(self.lg(file=str(f), level="ERROR"))
            a.log.debug("dbg")
        finally:
            del os.environ["LOG_LEVEL"]
        self.assertIn("dbg", f.read_text())

    def test_rotation(self):
        f = self.tmp / "r.log"
        a.setup_logging(self.lg(file=str(f), max_size_mb=0.01, backups=2))
        for i in range(400):
            a.log.info("line %d %s", i, "x" * 50)
        self.assertTrue((self.tmp / "r.log.1").exists())
        self.assertFalse((self.tmp / "r.log.3").exists())

    def test_unwritable_file_exits(self):
        blocker = self.tmp / "blocker"
        blocker.write_text("x")
        with self.assertRaises(SystemExit):
            a.setup_logging(self.lg(file=str(blocker / "sub" / "a.log")))

    def test_journal_records_decisions(self):
        j = self.tmp / "j" / "journal.jsonl"
        a.setup_logging(self.lg(journal=str(j)))
        watch = self.tmp / "watch"
        cfg, _, shows = make_cfg(self.tmp, method="local", seasons="create")
        (shows / "The Bear (2022)").mkdir()
        cfg["fallback"] = {"action": "leave"}
        cfg["categories"]["show"].pop("llm", None)

        def http(url, body, headers, label):
            return {"answers": {"kind": {"choice": "show", "confidence": 0.9}}}
        with mock.patch.object(a, "http_json", side_effect=http):
            a.process(cfg, "k", touch(watch, "The.Bear.S01E01.mkv"), dry_run=False)
            a.process(cfg, "k", touch(watch, "Other.S01E01.mkv"), dry_run=True)
            cfg["confidence_threshold"] = 0.99
            a.process(cfg, "k", touch(watch, "weird.bin"), dry_run=False)
        with mock.patch.object(a, "http_json", side_effect=RuntimeError("api down")):
            with self.assertRaises(RuntimeError):
                a.process(cfg, "k", touch(watch, "x.mkv"), dry_run=False)
        for h in journal_handlers():
            h.flush()
        recs = [json.loads(line) for line in j.read_text().splitlines()]
        self.assertEqual(len(recs), 4)
        r = recs[0]
        self.assertEqual((r["item"], r["category"], r["action"], r["dry_run"]), ("The.Bear.S01E01.mkv", "show", "move", False))
        self.assertEqual(r["subfolder"], "The Bear (2022)/Season 01")
        self.assertTrue(r["dest"].endswith("The Bear (2022)/Season 01/The.Bear.S01E01.mkv"))
        self.assertEqual(r["confidence"], 0.9)
        self.assertTrue(recs[1]["dry_run"])
        self.assertNotIn("subfolder", recs[1])
        self.assertEqual((recs[2]["category"], recs[2]["guessed"]), ("fallback", "show"))
        self.assertNotIn("dest", recs[2])
        self.assertEqual(recs[3]["error"], "api down")

    def test_journal_off_prints_nothing(self):
        a.setup_logging(self.lg())
        self.assertFalse(a.journal_log.propagate)
        a.journal({"item": "x"})  # must not raise or reach the console


def journal_handlers():
    return [h for h in a.journal_log.handlers if hasattr(h, "flush")]


class Examples(unittest.TestCase):
    def test_all_examples_load(self):
        files = sorted((Path(__file__).resolve().parent.parent / "examples").glob("*.yml"))
        files.append(Path(__file__).resolve().parent.parent / "config.example.yml")
        self.assertGreaterEqual(len(files), 7)
        for f in files:
            with self.subTest(f.name):
                a.load_config(f)


if __name__ == "__main__":
    unittest.main()
