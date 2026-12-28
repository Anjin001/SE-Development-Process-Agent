"""Executable build declarations in incoming and inherited checks."""
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome.execution import complete_build_outputs, normalize_checks, regression_checks
from se_agent.outcome.runner import run_check


class BuildDeclarations(unittest.TestCase):
    def test_bare_preparation_keeps_the_bound_assertion_and_files_before_a_consumer(self):
        build = dict(kind="test", argv=["python", "build.py"], timeout_seconds=300)
        contract = dict(build, expect="ready", produces=["out/first", "out/second"])
        read = dict(kind="test", argv=["python", "read.py"], expect="inspected")
        req = complete_build_outputs([build, read], [contract])
        plan = regression_checks(req, [contract])
        self.assertEqual(plan, [contract, read])
        self.assertNotIn("expect", build)
        self.assertNotIn("produces", build)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "source"
            root.mkdir()
            (root / "build.py").write_text(
                "from pathlib import Path\nPath('out').mkdir()\n"
                "for name in ('first','second'): (Path('out') / name).write_text('ok')\n"
                "print('ready')\n"
            )
            (root / "read.py").write_text(
                "from pathlib import Path\nassert Path('out/second').read_text() == 'ok'\nprint('inspected')\n"
            )
            for n, spec in enumerate(plan):
                result = run_check(root, spec, root.parent / str(n))
                self.assertEqual(result["status"], "passed", result["detail"])
                if n == 0:
                    self.assertTrue(set(contract["produces"]) <= {f["name"] for f in result["files"]})
            other = root.parent / "new"
            other.mkdir()
            (other / "build.py").write_text((root / "build.py").read_text().replace("ready", "unexpected"))
            self.assertEqual(run_check(other, plan[0], other.parent / "negative")["status"], "failed")

    def test_omitting_an_assertion_is_not_permission_to_choose_between_contracts(self):
        build = dict(kind="test", argv=["python", "build.py"])
        release = dict(build, expect="release", produces=["portable.bin"])
        debug = dict(release, expect="debug")
        self.assertEqual(complete_build_outputs([build], [release, debug]), [build])
        self.assertEqual(complete_build_outputs([build], [release, release]), [release])
        for variant in (dict(build, workspace="shared"), dict(build, expect="different"), dict(build, produces=[])):
            self.assertEqual(complete_build_outputs([variant], [release]), [variant])
        explicit = [build, dict(build, expect="other")]
        self.assertEqual(complete_build_outputs(explicit, [release]), explicit)

    def test_inherited_build_with_stronger_assertions_creates_exactly_one_output_set(self):
        from se_agent.outcome import assertions
        from se_agent.outcome.execution import inherited_builds
        from se_agent.outcome.protocol import digest
        thin = dict(kind="test", argv=["python", "make.py"], produces=["bundle"])
        more = dict(thin, expect="checked")
        full = dict(more, produces=["bundle", "launcher"])
        for declarations in ([thin, more, full], [more, thin, full], [full, thin, more]):
            plan, aliases = inherited_builds(declarations, [])
            self.assertEqual(plan, [full])
            self.assertEqual(aliases, {digest(assertions.normalized(s)): full for s in (thin, more)})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "source"
            root.mkdir()
            (root / "make.py").write_text(
                "for path in ('bundle','launcher'):\n with open(path,'x') as out: out.write('v1')\nprint('checked')\n"
            )
            check = run_check(root, plan[0], root.parent / 'receipts')
            self.assertEqual(check["status"], "passed", check)
            self.assertEqual({r["name"] for r in check["files"]}, {"bundle", "launcher", "output.log"})
        for variant in (dict(thin, argv=["python", "other.py"]), dict(thin, expect="additional"),
                        dict(thin, timeout_seconds=260), dict(thin, produces=["other"]),
                        dict(thin, workspace="clean"), dict(thin, network="offline")):
            self.assertEqual(inherited_builds([full, variant], []), ([full, variant], {}))
        self.assertEqual(inherited_builds([full, thin], [thin]), ([full, thin], {}))
        ordered = [dict(s, workspace="shared") for s in (thin, full)]
        self.assertEqual(inherited_builds(ordered, []), (ordered, {}))
        split = [thin, dict(kind="entry", argv=["python", "verify.py"]), full]
        self.assertEqual(inherited_builds(split, []), (split, {}))

    def test_new_consumer_cannot_overtake_the_shared_preparation_it_requests(self):
        from se_agent.outcome.execution import declare_shared

        pack = dict(kind="test", argv=["python", "assemble.py"], produces=["example.dat"])
        control = dict(kind="test", argv=["python", "measure.py"], expect="prepared")
        read = dict(kind="entry", argv=["python", "new-use.py"], expect="read current")
        history = [dict(s, workspace="shared") for s in (pack, control)]
        requested = declare_shared([pack, control, read], history)
        plan = regression_checks(requested, history, preserve=True)
        self.assertEqual(plan, [*history, read])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "source"
            root.mkdir()
            (root / "assemble.py").write_text("with open('example.dat','x') as f: f.write('current')")
            (root / "measure.py").write_text(
                "from pathlib import Path\nPath('observed').write_bytes(Path('example.dat').read_bytes())\n"
                "print('prepared')"
            )
            (root / "new-use.py").write_text("from pathlib import Path\nprint('read', Path('observed').read_text())")
            for i, spec in enumerate(plan):
                result = run_check(root, spec, root.parent / str(i))
                self.assertEqual(result["status"], "passed", result)

    def test_matching_build_revalidates_inherited_files_once_in_fresh_directory(self):
        build = dict(kind="test", argv=["python", "compile.py"], timeout_seconds=180)
        checked = dict(build, kind="build", cwd=".", produces=["app.bin"])
        pack = dict(kind="test", argv=["python", "pack.py"], produces=["release.bin"])
        requested = [build, pack]
        resolved = complete_build_outputs(requested, [checked, pack])
        plan = regression_checks(resolved, [checked, pack])
        self.assertEqual(plan, [dict(build, produces=["app.bin"]), pack])
        self.assertNotIn("produces", build)
        self.assertEqual(checked["kind"], "build")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "work"
            root.mkdir()
            # A repeated build in the same checkout must fail, just as a
            # noninteractive compiler can refuse to overwrite a full target.
            (root / "compile.py").write_text("with open('app.bin', 'xb') as f: f.write(b'current')")
            (root / "pack.py").write_text(
                "from pathlib import Path\nPath('release.bin').write_bytes(Path('app.bin').read_bytes())"
            )
            for i, spec in enumerate(plan):
                receipt = run_check(root, spec, Path(td) / str(i))
                self.assertEqual(receipt["status"], "passed", receipt["detail"])
                self.assertIn(spec["produces"][0], [f["name"] for f in receipt["files"]])
            self.assertEqual((root / "release.bin").read_bytes(), b"current")
            (root / "compile.py").write_text("print('no output this time')")
            missing = run_check(root, plan[0], Path(td) / "unchanged")
            self.assertEqual(missing["status"], "failed")

    def test_unambiguous_outputs_only_and_no_change_to_deliberate_sequences(self):
        request = dict(kind="test", argv=["compile"])
        prior = dict(request, produces=["server.bin"])
        alternate = dict(request, produces=["client.bin"])
        self.assertEqual(complete_build_outputs([request], [prior, alternate]), [request])
        self.assertEqual(complete_build_outputs([request], [prior, prior]), [prior])
        self.assertEqual(complete_build_outputs([request], [dict(prior, produces=[{}])]), [request])
        for different in (
            dict(request, produces=[]), alternate, dict(request, timeout_seconds=90), dict(request, cwd="sub"),
            dict(request, expect="report"), dict(request, network="offline"), dict(request, desktop="isolated"),
            dict(request, workspace="shared"), dict(request, kind="entry"),
        ):
            self.assertEqual(complete_build_outputs([different], [prior]), [different])
        for repeated in ([request, prior], [prior, request], [request, dict(request, cwd=".")]):
            self.assertEqual(complete_build_outputs(repeated, [prior]), repeated)

    def test_inherited_deadline_variant_cannot_move_packaging_ahead_of_requested_build(self):
        seed = dict(kind="test", argv=["prepare"], produces=["inputs"])
        build = dict(kind="test", argv=["compile", "--overwrite"], produces=["app"])
        pack = dict(kind="test", argv=["archive"], produces=["release.zip"])
        verify = dict(kind="entry", argv=["launch"])
        for seconds in (None, 240):
            with self.subTest(seconds=seconds):
                old, current = pack, dict(pack, timeout_seconds=240)
                if seconds:
                    old, current = current, old
                # Earlier revisions appended a changed build command after
                # otherwise valid packaging checks. Preserve both deadlines.
                history = [seed, old, current, verify, build]
                plan = regression_checks([build, current, verify], history, priority=[old])
                self.assertEqual(plan, [seed, build, current, verify, old])
                self.assertEqual(regression_checks([verify], [seed, build, old, verify]),
                                 [seed, build, old, verify])

    def test_partial_recheck_preserves_prior_output_and_shared_fixtures(self):
        from se_agent.outcome.regression import selection

        prepare = dict(kind="setup", argv=["python", "setup.py"])
        fixture = dict(kind="test", argv=["python", "seed.py"])
        scene = dict(kind="browser", argv=[], file="index.html", steps=[dict(action="visible", selector="h1")])
        build = dict(kind="test", argv=["python", "package.py"], produces=["output.zip"])
        open_app = dict(kind="entry", argv=["python", "verify.py"])
        later = dict(kind="test", argv=["python", "report.py"], produces=["report.txt"])
        inherited = [prepare, fixture, scene, build, open_app, later]
        for request in (open_app, dict(open_app, desktop="isolated"), dict(open_app, timeout_seconds=270)):
            with self.subTest(request=request):
                manifest = regression_checks([request], inherited, priority=[open_app])
                checks = selection(manifest, [request], [open_app], allow_defer=True)
                self.assertEqual(checks[:4], [prepare, fixture, build, request])
                self.assertLess(checks.index(request), checks.index(later))
                self.assertEqual(checks.count(build), 1)
                self.assertIn(scene, manifest)
        retired = regression_checks([open_app], [prepare, fixture, build], priority=[open_app])
        self.assertEqual(retired, [prepare, fixture, build, open_app])
        self.assertEqual(regression_checks([open_app, build], [build, open_app]), [open_app, build])

    def test_rewritten_entry_pulls_in_omitted_build_from_end_of_history(self):
        # A replacement build was appended to required in the previous batch.
        # The new command has a different identity and names the artifact.
        build = dict(kind="test", argv=["pack"], produces=["out/a.zip", "out/b.zip"], workspace="shared")
        previous = dict(kind="entry", argv=["check", "b"])
        other = dict(kind="test", argv=["other"], workspace="shared")
        retry = dict(previous, argv=["check", "--archive", "out/b.zip"], workspace="shared")
        history = [other, build]
        for reader in (retry, dict(retry, cwd="out", argv=["check", "b.zip"]),
                       dict(retry, package="out/b.zip", argv=["check"])):
            with self.subTest(reader=reader):
                self.assertEqual(regression_checks([reader], history, priority=[previous]),
                                 [build, reader, other])
        for independent in (dict(retry, workspace="clean"), dict(retry, argv=["check", "other/b.zip"])):
            self.assertEqual(regression_checks([independent], history, priority=[previous]),
                             [independent, *history])
        # Don't rewrite an explicitly submitted order or guess between competing builds.
        self.assertEqual(regression_checks([retry, build], history, priority=[previous]), [retry, build, other])
        self.assertEqual(regression_checks([retry], [retry, build], priority=[retry]), [retry, build])
        alt = dict(build, argv=["alternative"])
        self.assertEqual(regression_checks([retry], [alt, build], priority=[previous]), [retry, alt, build])

    def test_repair_rebuilds_artifact_before_running_consumer_in_a_fresh_directory(self):
        build = dict(kind="test", argv=["python", "assemble.py"], produces=["release.txt"])
        launch = dict(kind="entry", argv=["python", "start.py"], expect="current release")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "assemble.py").write_text("from pathlib import Path\nPath('release.txt').write_text('current release')")
            (root / "start.py").write_text("from pathlib import Path\nprint(Path('release.txt').read_text())")
            manifest = regression_checks([launch], [build, launch], priority=[launch])
            self.assertEqual(len(manifest), 2)
            for i, spec in enumerate(manifest):
                result = run_check(root, spec, root.parent / str(i))
                self.assertEqual(result["status"], "passed", result["detail"])

    def test_replay_label_never_implies_success_or_discards_requirements(self):
        original = dict(kind="test", argv=["python", "compile.py"], timeout_seconds=120)
        proof = dict(replay="51b89e8d61d1", status="passed", request=original)
        checks = normalize_checks(
            dict(checks=[dict(kind="build", argv=original["argv"], replay=proof["replay"],
                              expect=["done", "version 2"], produces=["product.txt"])]),
            [proof],
        )
        self.assertEqual(checks, [dict(original, expect=["done", "version 2"], produces=["product.txt"])])
        self.assertEqual(proof["request"]["kind"], "test")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "candidate"
            root.mkdir()
            script = root / "compile.py"
            script.write_text("print('done')\n", encoding="utf8")
            fail = run_check(root, checks[0], root.parent / "bad-assertion")
            self.assertEqual(fail["status"], "failed")
            self.assertIn("version 2", fail["detail"])
            script.write_text("print('version 2 done')\n", encoding="utf8")
            failed = run_check(root, checks[0], root.parent / "no-output")
            self.assertEqual(failed["status"], "failed")
            self.assertIn("product.txt", failed["detail"])

    def test_legacy_receipt_executes_at_current_revision_and_remains_unmodified(self):
        # A prior accepted branch can have a deferred build in its sealed regression manifest.
        legacy = dict(kind="build", argv=["python", "compile.py"], timeout_seconds=120,
                      produces=["package.txt"], expect="assembled")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "source"
            root.mkdir()
            (root / "compile.py").write_text("from pathlib import Path\n"
                                             "Path('package.txt').write_text('current revision')\n"
                                             "print('assembled')\n", encoding="utf8")
            outcome = run_check(root, legacy, root.parent / "proof")
            self.assertEqual(outcome["status"], "passed", outcome["detail"])
            self.assertEqual(outcome["exit_code"], 0)
            self.assertEqual(outcome["kind"], "test")
            self.assertEqual(outcome["spec"], dict(legacy, kind="test"))
            self.assertEqual(legacy["kind"], "build")
            self.assertEqual((root.parent / "proof" / "package.txt").read_text(), "current revision")

    def test_inherited_default_timeout_collapses_only_equivalent_build(self):
        call = ["node", "scripts/build.js"]
        old = dict(kind="build", argv=call, timeout_seconds=120)
        requested = dict(kind="test", argv=call)
        other = [
            dict(old, expect="first"), dict(old, produces=["artifact.bin"]),
            dict(old, cwd="other"), dict(old, timeout_seconds=900), dict(old, workspace="isolated"),
        ]
        result = regression_checks([requested], [old, *other])
        self.assertEqual(result, [requested, *[dict(spec, kind="test") for spec in other]])
        self.assertEqual(regression_checks([], [old]), [dict(old, kind="test")])
        self.assertTrue(all(x["kind"] == "build" for x in [old, *other]))

    def test_invalid_actions_feedback_precedes_attempt_not_a_validated_result(self):
        for item in [
            dict(kind="build", argv=[]), dict(kind="build", argv="python compile.py"),
            dict(kind="build", argv=["python"], steps=[dict(click="sign in")]),
            dict(kind="build", argv=["python"], expect_no_external=True),
            dict(kind="unknown", argv=["python", "compile.py"]),
        ]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                normalize_checks(dict(checks=[dict(argv=["python", "first.py"]), item]))
        for alias in ("command", "build"):
            self.assertEqual(normalize_checks(dict(checks=[dict(kind=alias, argv=["git", "status"])]))[0]["kind"], "inspect")
            self.assertEqual(normalize_checks(dict(checks=[dict(kind=alias, argv=["python", "script.py"])]))[0]["kind"], "test")

    def test_failed_build_exit_is_not_a_test_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "candidate"
            root.mkdir()
            (root / "bad.py").write_text("raise SystemExit(3)\n", encoding="utf8")
            receipt = run_check(root, dict(kind="build", argv=["python", "bad.py"]), root.parent / "evidence")
            self.assertEqual((receipt["status"], receipt["exit_code"]), ("failed", 3))
