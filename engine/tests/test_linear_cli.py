import importlib.util, io, json, os, tempfile, types, unittest
from unittest import mock


def _load(name, *relpath):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(os.path.dirname(__file__), *relpath))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Load by unique module name so discovery doesn't collide with the memory
# adapter's identically-named `cli` module (both shadow sys.modules["cli"]).
cli = _load("cadence_linear_cli", "..", "linear", "cli.py")

ENV = {
    "LINEAR_API_KEY": "k",
    "LINEAR_TEAM_ID": "team-1",
    "LINEAR_PROJECT_ID": "proj-1",
    "LINEAR_TEAM_NAME": "Acme",
    "LINEAR_ASSIGNEE_ID": "user-1",
}

def fake_post(captured):
    def _post(query, variables, env):
        captured["query"] = query
        captured["variables"] = variables
        return captured["response"]
    return _post

class TestHelpVerb(unittest.TestCase):
    def test_help_prints_usage_and_exits_zero(self):
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = cli.main(["help"])
        self.assertEqual(rc, 0)
        self.assertIn("usage: cadence linear", buf.getvalue())
        self.assertIn("issues-list", buf.getvalue())

    def test_help_for_one_verb_shows_its_flags(self):
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = cli.main(["help", "issues-list"])
        self.assertEqual(rc, 0)
        self.assertIn("--label", buf.getvalue())

    def test_help_for_unknown_verb_fails(self):
        with mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["help", "nope"])
class TestCommentUpdate(unittest.TestCase):
    def _post(self, calls, comment_issue="STU-1", team="team-1"):
        def post(query, variables, env):
            calls.append((query, variables))
            if "comment(id" in query:
                return {"comment": {"id": "c-9", "issue": {"id": comment_issue}}}
            if "team { id } project" in query:
                return {"issue": {"team": {"id": team},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "commentUpdate" in query:
                return {"commentUpdate": {"success": True}}
            raise AssertionError(query)
        return post

    def test_comment_update_rewrites_body_after_scope_check(self):
        calls = []
        args = types.SimpleNamespace(id="c-9", body="fixed", body_file=None)
        out = cli.cmd_comment_update(args, ENV, post=self._post(calls))
        self.assertEqual(out, {"id": "c-9", "issue": "STU-1", "success": True})
        q, v = calls[-1]
        self.assertIn("commentUpdate", q)
        self.assertEqual(v, {"id": "c-9", "input": {"body": "fixed"}})
        self.assertTrue(any("team { id } project" in q for q, _ in calls))

    def test_comment_update_reads_body_file(self):
        calls = []
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write("# From file\n")
        args = types.SimpleNamespace(id="c-9", body=None, body_file=fh.name)
        cli.cmd_comment_update(args, ENV, post=self._post(calls))
        self.assertEqual(calls[-1][1]["input"]["body"], "# From file\n")

    def test_comment_update_refuses_out_of_scope_issue(self):
        args = types.SimpleNamespace(id="c-9", body="x", body_file=None)
        with self.assertRaisesRegex(cli.LinearError, "outside the configured team"):
            cli.cmd_comment_update(args, ENV, post=self._post([], team="other"))

    def test_comment_update_requires_exactly_one_body(self):
        for body, body_file in ((None, None), ("x", "/tmp/x.md")):
            args = types.SimpleNamespace(id="c-9", body=body, body_file=body_file)
            with self.assertRaises(cli.LinearError):
                cli.cmd_comment_update(args, ENV, post=self._post([]))

    def test_comment_update_unknown_comment(self):
        def post(query, variables, env):
            return {"comment": None}
        args = types.SimpleNamespace(id="c-9", body="x", body_file=None)
        with self.assertRaisesRegex(cli.LinearError, "not found"):
            cli.cmd_comment_update(args, ENV, post=post)

    def test_issue_get_comments_carry_ids(self):
        self.assertIn("comments { nodes { id body", cli._ISSUE_GET_Q)

    def test_parser_accepts_comment_update(self):
        args = cli._build_parser().parse_args(["comment-update", "c-9", "--body-file", "n.md"])
        self.assertEqual((args.id, args.body_file), ("c-9", "n.md"))


class TestReadVerbs(unittest.TestCase):
    def test_teams_shapes_result(self):
        cap = {"response": {"teams": {"nodes": [
            {"id": "team-1", "key": "ACM", "name": "Acme"}]}}}
        out = cli.cmd_teams(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(out, [{"id": "team-1", "key": "ACM", "name": "Acme"}])

    def test_issues_list_scopes_to_team_and_project(self):
        cap = {"response": {"issues": {"nodes": []}}}
        args = types.SimpleNamespace(label="agent:build", state=None, assignee=None)
        cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        f = cap["variables"]["filter"]
        self.assertEqual(f["team"]["id"]["eq"], "team-1")
        self.assertEqual(f["project"]["id"]["eq"], "proj-1")
        self.assertEqual(f["labels"]["name"]["eq"], "agent:build")

    def test_issues_list_marks_detail_access_without_hiding_other_issues(self):
        nodes = [{"assignee": a} for a in ({"id": "user-1"}, {"id": "user-2"}, None)]
        cap = {"response": {"issues": {"nodes": nodes}}}
        args = types.SimpleNamespace(fields="can_get")
        self.assertEqual(cli.cmd_issues_list(args, ENV, post=fake_post(cap)),
                         [{"can_get": True}, {"can_get": False}, {"can_get": False}])
        env = dict(ENV, LINEAR_ASSIGNEE_ID="")
        self.assertFalse(any(i["can_get"] for i in cli.cmd_issues_list(args, env, post=fake_post(cap))))

    def test_issues_list_assignee_me_uses_env(self):
        cap = {"response": {"issues": {"nodes": []}}}
        args = types.SimpleNamespace(label=None, state=None, assignee="me")
        cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertEqual(
            cap["variables"]["filter"]["assignee"]["id"]["eq"], "user-1")

    def test_issues_list_open_excludes_terminal_states(self):
        cap = {"response": {"issues": {"nodes": []}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, open=True)
        cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        f = cap["variables"]["filter"]
        self.assertEqual(set(f["state"]["type"]["nin"]), {"completed", "canceled"})

    def test_issues_list_open_refuses_explicit_state(self):
        cap = {"response": {"issues": {"nodes": []}}}
        args = types.SimpleNamespace(label=None, state="Done", assignee=None, open=True)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issues_list(args, ENV, post=fake_post(cap))

    def test_issues_list_parser_accepts_open(self):
        args = cli._build_parser().parse_args(["issues-list", "--open"])
        self.assertTrue(args.open)

    def test_issues_list_paginates_and_preserves_created_at(self):
        calls = []
        def post(query, variables, env):
            calls.append(variables)
            node = {
                "id": "i%s" % len(calls),
                "identifier": "STU-%s" % len(calls),
                "title": "T%s" % len(calls),
                "url": "u",
                "createdAt": "2026-06-0%sT00:00:00Z" % len(calls),
                "description": "d",
                "priority": 2,
                "state": {"name": "Todo", "type": "started"},
                "assignee": {"name": "D", "id": "user-1"},
                "labels": {"nodes": []},
                "cycle": None,
            }
            return {"issues": {"nodes": [node], "pageInfo": {
                "hasNextPage": len(calls) == 1,
                "endCursor": "cursor-1" if len(calls) == 1 else None,
            }}}
        args = types.SimpleNamespace(label=None, state=None, assignee="me", limit=None)
        out = cli.cmd_issues_list(args, ENV, post=post)

        self.assertEqual([i["identifier"] for i in out], ["STU-1", "STU-2"])
        self.assertEqual(out[0]["createdAt"], "2026-06-01T00:00:00Z")
        self.assertIsNone(calls[0].get("after"))
        self.assertEqual(calls[1].get("after"), "cursor-1")

    def test_issue_get_returns_full_shape(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issue": {
                "id": "i1", "identifier": "STU-1", "title": "T", "url": "u",
                "description": "d", "state": {"name": "Todo"}, "priority": 2,
                "assignee": {"name": "D"}, "labels": {"nodes": [{"name": "Bug"}]},
                "cycle": {"number": 5}, "comments": {"nodes": []},
                "relations": {"nodes": []}, "children": {"nodes": []}}}
        args = types.SimpleNamespace(id="STU-1")
        out = cli.cmd_issue_get(args, ENV, post=post)
        self.assertEqual(out["identifier"], "STU-1")
        self.assertEqual(out["state"], "Todo")
        self.assertEqual(out["labels"], ["Bug"])
        self.assertEqual(out["cycle"], 5)

    def test_issue_get_field_returns_only_that_value(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issue": {"id": "i1", "identifier": "STU-1", "title": "T",
                              "url": "u", "description": "# Spec\n\nbody",
                              "labels": {"nodes": [{"name": "Bug"}]}}}
        args = types.SimpleNamespace(id="STU-1", field="description")
        self.assertEqual(cli.cmd_issue_get(args, ENV, post=post), "# Spec\n\nbody")
        args = types.SimpleNamespace(id="STU-1", field="labels")
        self.assertEqual(cli.cmd_issue_get(args, ENV, post=post), ["Bug"])

    def test_issue_get_field_rejects_unknown_name(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issue": {"id": "i1", "identifier": "STU-1", "title": "T", "url": "u"}}
        args = types.SimpleNamespace(id="STU-1", field="nope")
        with self.assertRaisesRegex(cli.LinearError, "unknown field 'nope'"):
            cli.cmd_issue_get(args, ENV, post=post)

    def test_issues_list_fields_projects_each_issue(self):
        cap = {"response": {"issues": {"nodes": [
            {"id": "i1", "identifier": "STU-1", "title": "T", "url": "u",
             "description": "long", "state": {"name": "Todo", "type": "unstarted"},
             "labels": {"nodes": [{"name": "Bug"}]}}]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None,
                                     fields="identifier,state,labels,nope")
        out = cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertEqual(out, [{"identifier": "STU-1", "state": "Todo", "labels": ["Bug"]}])

    def test_main_prints_a_string_field_raw(self):
        buf = io.StringIO()
        with mock.patch.object(cli, "load_env", return_value=dict(ENV)), \
                mock.patch.dict(cli._DISPATCH, {"issue-get": lambda a, e: "# Spec\n\nbody"}), \
                mock.patch("sys.stdout", buf):
            rc = cli.main(["issue-get", "STU-1", "--field", "description"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue(), "# Spec\n\nbody\n")

    def test_issue_get_surfaces_linked_documents(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issue": {
                "id": "i1", "identifier": "STU-1", "title": "T", "url": "u",
                "documents": {"nodes": [{"id": "doc-9", "title": "Spec — STU-1", "url": "du"}]}}}
        out = cli.cmd_issue_get(types.SimpleNamespace(id="STU-1"), ENV, post=post)
        self.assertEqual(out["documents"], [{"id": "doc-9", "title": "Spec — STU-1", "url": "du"}])

    def test_doc_get_returns_body_when_in_scope(self):
        cap = {"response": {"document": {
            "id": "doc-9", "title": "Spec", "url": "du", "content": "## Problem\n...",
            "issue": {"team": {"id": "team-1"}}}}}
        out = cli.cmd_doc_get(types.SimpleNamespace(id="doc-9"), ENV, post=fake_post(cap))
        self.assertEqual(out["content"], "## Problem\n...")
        self.assertEqual(out["id"], "doc-9")

    def test_doc_get_rejects_out_of_team_scope(self):
        cap = {"response": {"document": {
            "id": "doc-9", "content": "x", "issue": {"team": {"id": "other-team"}}}}}
        with self.assertRaises(cli.LinearError):
            cli.cmd_doc_get(types.SimpleNamespace(id="doc-9"), ENV, post=fake_post(cap))

    def test_doc_get_rejects_missing_document(self):
        with self.assertRaises(cli.LinearError):
            cli.cmd_doc_get(types.SimpleNamespace(id="nope"), ENV,
                            post=fake_post({"response": {"document": None}}))

    def test_issue_get_rejects_out_of_assignee_scope(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-2"}}}
            return {"issue": {"id": "i1"}}
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_get(types.SimpleNamespace(id="i1"), ENV, post=post)

    def test_viewer_returns_current_user(self):
        cap = {"response": {"viewer": {"id": "user-1", "name": "Dee", "email": "d@x"}}}
        out = cli.cmd_viewer(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(out, {"id": "user-1", "name": "Dee", "email": "d@x"})

    def test_projects_list_scopes_to_team(self):
        cap = {"response": {"team": {"projects": {"nodes": [
            {"id": "proj-1", "name": "Alpha"}, {"id": "proj-2", "name": "Beta"}]}}}}
        out = cli.cmd_projects_list(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(out, [{"id": "proj-1", "name": "Alpha"},
                               {"id": "proj-2", "name": "Beta"}])
        self.assertEqual(cap["variables"]["teamId"], "team-1")

    def _doc_by_issue_post(self, docs):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "documents { nodes" in query:
                return {"issue": {"documents": {"nodes": docs}}}
            if "document(id" in query:
                return {"document": {"id": variables["id"], "title": "Spec", "url": "u",
                                     "content": "# body", "issue": {"team": {"id": "team-1"}}}}
            raise AssertionError(query)
        return post

    def test_doc_get_by_issue_returns_its_only_document(self):
        args = types.SimpleNamespace(id=None, issue="STU-1")
        out = cli.cmd_doc_get(args, ENV, post=self._doc_by_issue_post(
            [{"id": "doc-9", "title": "Spec", "url": "u"}]))
        self.assertEqual(out["id"], "doc-9")
        self.assertEqual(out["content"], "# body")

    def test_doc_get_by_issue_fails_when_none(self):
        args = types.SimpleNamespace(id=None, issue="STU-1")
        with self.assertRaisesRegex(cli.LinearError, "no documents"):
            cli.cmd_doc_get(args, ENV, post=self._doc_by_issue_post([]))

    def test_doc_get_by_issue_lists_candidates_when_several(self):
        args = types.SimpleNamespace(id=None, issue="STU-1")
        with self.assertRaisesRegex(cli.LinearError, "doc-9.*doc-10"):
            cli.cmd_doc_get(args, ENV, post=self._doc_by_issue_post(
                [{"id": "doc-9", "title": "Spec", "url": "u"},
                 {"id": "doc-10", "title": "Plan", "url": "u"}]))

    def test_doc_get_needs_exactly_one_of_id_or_issue(self):
        for i, iss in ((None, None), ("doc-9", "STU-1")):
            with self.assertRaises(cli.LinearError):
                cli.cmd_doc_get(types.SimpleNamespace(id=i, issue=iss), ENV,
                                post=self._doc_by_issue_post([]))

    def test_doc_get_parser_accepts_issue_flag(self):
        args = cli._build_parser().parse_args(["doc-get", "--issue", "STU-1"])
        self.assertEqual((args.id, args.issue), (None, "STU-1"))

    def test_projects_list_requires_team_id(self):
        env = dict(ENV); env["LINEAR_TEAM_ID"] = ""
        with self.assertRaises(cli.LinearError):
            cli.cmd_projects_list(types.SimpleNamespace(), env, post=lambda *a: {})

    def test_cycles_list_shapes(self):
        cap = {"response": {"cycles": {"nodes": [
            {"id": "c1", "number": 5, "name": "C5",
             "startsAt": "2026-06-01", "endsAt": "2026-06-14"}]}}}
        out = cli.cmd_cycles_list(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(out[0]["number"], 5)
        self.assertEqual(out[0]["starts_at"], "2026-06-01")

    def test_states_list_orders_by_type_then_position(self):
        # Linear's position alone interleaves the board's type groups; the
        # command must return states as the board shows them.
        cap = {"response": {"workflowStates": {"nodes": [
            {"id": "s3", "name": "Done", "type": "completed", "position": 0},
            {"id": "s2", "name": "In Progress", "type": "started", "position": 1},
            {"id": "s1", "name": "Todo", "type": "unstarted", "position": 2},
            {"id": "s4", "name": "Cancelled", "type": "canceled", "position": 0},
            {"id": "s0", "name": "Triage", "type": "triage", "position": 9},
            {"id": "s2b", "name": "In Review", "type": "started", "position": 3}]}}}
        out = cli.cmd_states_list(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual([n["name"] for n in out],
                         ["Triage", "Todo", "In Progress", "In Review", "Done", "Cancelled"])
        self.assertEqual(out[2]["type"], "started")
        self.assertEqual(cap["variables"]["teamId"], "team-1")

    def test_states_list_requires_team_id(self):
        env = dict(ENV); env["LINEAR_TEAM_ID"] = ""
        with self.assertRaises(cli.LinearError):
            cli.cmd_states_list(types.SimpleNamespace(), env, post=lambda *a: {})

    def test_issue_get_surfaces_branch_name_and_attachments(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            self.assertIn("branchName", query)
            self.assertIn("attachments", query)
            return {"issue": {
                "id": "i1", "identifier": "STU-1", "title": "T", "url": "u",
                "branchName": "dee/stu-1-t",
                "attachments": {"nodes": [
                    {"title": "PR #7", "url": "https://github.com/x/y/pull/7",
                     "sourceType": "github"}]}}}
        out = cli.cmd_issue_get(types.SimpleNamespace(id="STU-1"), ENV, post=post)
        self.assertEqual(out["branch_name"], "dee/stu-1-t")
        self.assertEqual(out["attachments"][0]["url"], "https://github.com/x/y/pull/7")

    def test_issue_update_description_file_replaces_description(self):
        sent = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issueUpdate(" in query:
                sent.update(variables["input"])
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write("## Problem\nmerged text\n")
            path = fh.name
        try:
            args = types.SimpleNamespace(
                id="i1", priority=None, title=None, estimate=None, state=None,
                state_type=None, cycle=None, description_file=path,
                add_label=None, remove_label=None)
            out = cli.cmd_issue_update(args, ENV, post=post)
        finally:
            os.unlink(path)
        self.assertTrue(out["success"])
        self.assertEqual(sent["description"], "## Problem\nmerged text\n")
        self.assertNotIn("labelIds", sent)

    def _update_post(self, sent, current_description="Reporter's words."):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issue(id:$id){ description }" in query:
                sent["read_description"] = True
                return {"issue": {"description": current_description}}
            if "issueUpdate(" in query:
                sent.update(variables["input"])
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        return post

    def _update_args(self, **overrides):
        base = dict(id="i1", priority=None, title=None, estimate=None, state=None,
                    state_type=None, cycle=None, description=None, description_file=None,
                    append_description=None, append_description_file=None,
                    add_label=None, remove_label=None)
        base.update(overrides)
        return types.SimpleNamespace(**base)

    def test_issue_update_inline_description_replaces_without_reading(self):
        sent = {}
        cli.cmd_issue_update(self._update_args(description="New text"), ENV,
                             post=self._update_post(sent))
        self.assertEqual(sent["description"], "New text")
        self.assertNotIn("read_description", sent)

    def test_issue_update_append_keeps_current_text(self):
        sent = {}
        cli.cmd_issue_update(self._update_args(append_description="## Spec\n- step\n"),
                             ENV, post=self._update_post(sent, "Reporter's words.\n"))
        self.assertTrue(sent["read_description"])
        self.assertEqual(sent["description"], "Reporter's words.\n\n## Spec\n- step\n")

    def test_issue_update_append_to_empty_description(self):
        sent = {}
        cli.cmd_issue_update(self._update_args(append_description="Only block"),
                             ENV, post=self._update_post(sent, None))
        self.assertEqual(sent["description"], "Only block\n")

    def test_issue_update_append_file(self):
        sent = {}
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write("## From file\n")
            path = fh.name
        try:
            cli.cmd_issue_update(self._update_args(append_description_file=path), ENV,
                                 post=self._update_post(sent, "Old"))
        finally:
            os.unlink(path)
        self.assertEqual(sent["description"], "Old\n\n## From file\n")

    def test_issue_update_refuses_mixed_description_options(self):
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(self._update_args(description="a", append_description="b"),
                                 ENV, post=self._update_post({}))

    def test_issue_update_refuses_blank_append(self):
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(self._update_args(append_description="  \n"), ENV,
                                 post=self._update_post({}))

    def test_issues_list_includes_canonical_stage(self):
        cap = {"response": {"issues": {"nodes": [{
            "id": "i1", "identifier": "ENG-1", "title": "T", "url": "u",
            "labels": {"nodes": [{"name": "agent:specced"}]},
        }]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, limit=None)
        out = cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertEqual(out[0]["stage"]["name"], "specced")
        self.assertEqual(out[0]["stage"]["advance"], "agent:build")

    def _blocked_node(self, blocker_state, blocker_labels):
        return {
            "id": "i1", "identifier": "ENG-2", "title": "T", "url": "u",
            "labels": {"nodes": [{"name": "agent:build"}]},
            "inverseRelations": {"nodes": [{
                "type": "blocks",
                "issue": {"identifier": "ENG-1",
                          "state": {"name": "S", "type": blocker_state},
                          "labels": {"nodes": [{"name": n} for n in blocker_labels]}},
            }]},
        }

    def test_issues_list_marks_blocked_until_blocker_merged(self):
        cap = {"response": {"issues": {"nodes": [
            self._blocked_node("started", ["agent:pr-open"])]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, limit=None)
        out = cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertEqual(out[0]["blocked_by"], ["ENG-1"])
        self.assertTrue(out[0]["blocked"])
        self.assertIn("inverseRelations", cap["query"])

    def test_blocked_clears_when_blocker_completed(self):
        cap = {"response": {"issues": {"nodes": [self._blocked_node("completed", [])]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, limit=None)
        out = cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertFalse(out[0]["blocked"])

    def test_pr_open_mode_clears_blocked_at_open_pr(self):
        env = dict(ENV, DEPS_SATISFIED_WHEN="pr-open")
        cap = {"response": {"issues": {"nodes": [
            self._blocked_node("started", ["agent:pr-open"])]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, limit=None)
        out = cli.cmd_issues_list(args, env, post=fake_post(cap))
        self.assertFalse(out[0]["blocked"])

    def test_related_but_not_blocking_relation_does_not_block(self):
        node = self._blocked_node("started", [])
        node["inverseRelations"]["nodes"][0]["type"] = "related"
        cap = {"response": {"issues": {"nodes": [node]}}}
        args = types.SimpleNamespace(label=None, state=None, assignee=None, limit=None)
        out = cli.cmd_issues_list(args, ENV, post=fake_post(cap))
        self.assertEqual(out[0]["blocked_by"], [])
        self.assertFalse(out[0]["blocked"])


class TestProjectGet(unittest.TestCase):
    def test_reads_configured_project_description(self):
        cap = {"response": {"project": {
            "id": "proj-1", "name": "App", "description": "Make onboarding self-serve."}}}
        out = cli.cmd_project_get(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(cap["variables"], {"id": "proj-1"})
        self.assertEqual(out, {"id": "proj-1", "name": "App",
                               "description": "Make onboarding self-serve."})

    def test_requires_project_id(self):
        env = dict(ENV); env.pop("LINEAR_PROJECT_ID")
        with self.assertRaises(cli.LinearError):
            cli.cmd_project_get(types.SimpleNamespace(), env, post=fake_post({"response": {}}))


def routing_post(routes, calls):
    """Dispatch a fake response by substring of the query; record every call."""
    def _post(query, variables, env):
        calls.append((query, variables))
        for needle, resp in routes:
            if needle in query:
                return resp
        raise AssertionError("unexpected query: " + query.strip()[:80])
    return _post


class TestIssueCreate(unittest.TestCase):
    def _env(self, **extra):
        env = dict(ENV)
        env.update(extra)
        return env

    def _labels_resp(self):
        return {"issueLabels": {"nodes": [
            {"id": "lbl-proposed", "name": "agent:proposed"},
            {"id": "lbl-bug", "name": "Bug"}]}}

    def _issues_resp(self, n_open, state=("Backlog", "backlog")):
        nodes = [{"id": "i%d" % i, "identifier": "STU-%d" % i, "title": "t",
                  "url": "u", "state": {"name": state[0], "type": state[1]},
                  "labels": {"nodes": [{"name": "agent:proposed"}]}}
                 for i in range(n_open)]
        return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}

    def _body(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)
        f.write(text); f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_creates_scoped_proposal_with_forced_label(self):
        calls = []
        post = routing_post([
            ("issues(", self._issues_resp(0)),
            ("issueLabels", self._labels_resp()),
            ("issueCreate", {"issueCreate": {"success": True, "issue": {
                "id": "new-1", "identifier": "STU-9", "url": "https://x"}}}),
        ], calls)
        args = types.SimpleNamespace(
            title="Add retry to importer",
            body_file=self._body("Why this serves the goal.\n"), label=["Bug"])
        out = cli.cmd_issue_create(args, self._env(), post=post)
        inp = calls[-1][1]["input"]
        self.assertEqual(inp["teamId"], "team-1")
        self.assertEqual(inp["projectId"], "proj-1")
        self.assertEqual(inp["assigneeId"], "user-1")
        self.assertEqual(inp["title"], "Add retry to importer")
        self.assertEqual(inp["description"], "Why this serves the goal.")
        self.assertIn("lbl-proposed", inp["labelIds"])
        self.assertIn("lbl-bug", inp["labelIds"])
        self.assertEqual(out, {"id": "new-1", "identifier": "STU-9",
                               "url": "https://x", "success": True})

    def test_refuses_when_open_proposals_reach_cap(self):
        calls = []
        post = routing_post([("issues(", self._issues_resp(2))], calls)
        args = types.SimpleNamespace(title="One more",
                                     body_file=self._body("x"), label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_create(args, self._env(ROADMAP_MAX_OPEN="2"), post=post)
        self.assertFalse(any("issueCreate" in q for q, _ in calls))

    def test_cancelled_proposals_do_not_count_toward_cap(self):
        calls = []
        post = routing_post([
            ("issues(", self._issues_resp(3, state=("Cancelled", "canceled"))),
            ("issueLabels", self._labels_resp()),
            ("issueCreate", {"issueCreate": {"success": True, "issue": {
                "id": "new-2", "identifier": "STU-10", "url": "https://x"}}}),
        ], calls)
        args = types.SimpleNamespace(title="T", body_file=self._body("b"), label=None)
        out = cli.cmd_issue_create(args, self._env(ROADMAP_MAX_OPEN="3"), post=post)
        self.assertTrue(out["success"])

    def test_requested_issue_skips_cap_and_proposed_label(self):
        calls = []
        post = routing_post([
            ("issues(", self._issues_resp(9)),
            ("issueLabels", self._labels_resp()),
            ("issueCreate", {"issueCreate": {"success": True, "issue": {
                "id": "new-3", "identifier": "STU-11", "url": "https://x"}}}),
        ], calls)
        args = types.SimpleNamespace(title="T", body_file=self._body("b"),
                                     label=["Bug"], requested=True)
        out = cli.cmd_issue_create(args, self._env(ROADMAP_MAX_OPEN="2"), post=post)
        self.assertTrue(out["success"])
        self.assertEqual(calls[-1][1]["input"]["labelIds"], ["lbl-bug"])

    def test_requested_issue_refuses_agent_labels(self):
        calls = []
        args = types.SimpleNamespace(title="T", body_file=self._body("b"),
                                     label=["agent:auto"], requested=True)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_create(args, self._env(), post=routing_post([], calls))
        self.assertEqual(calls, [])


class TestIssueAssign(unittest.TestCase):
    """`issue-update --assignee me` is the one write allowed on an unassigned
    issue: it claims the ticket so the usual assignee boundary applies after."""

    def _post(self, calls, assignee=None, team="team-1", project="proj-1"):
        def post(query, variables, env):
            calls.append((query, variables))
            if "team { id } project" in query:
                return {"issue": {"team": {"id": team}, "project": {"id": project},
                                  "assignee": assignee}}
            if "issueUpdate" in query:
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            raise AssertionError(query)
        return post

    def _args(self, **kw):
        base = dict(id="STU-1", assignee="me", priority=None, state=None, state_type=None,
                    title=None, estimate=None, cycle=None, description=None,
                    description_file=None, append_description=None,
                    append_description_file=None, add_label=None, remove_label=None)
        base.update(kw)
        return types.SimpleNamespace(**base)

    def test_claims_unassigned_issue_for_me(self):
        calls = []
        out = cli.cmd_issue_update(self._args(), ENV, post=self._post(calls))
        self.assertEqual(out, {"id": "STU-1", "success": True})
        q, v = calls[-1]
        self.assertIn("issueUpdate", q)
        self.assertEqual(v["input"], {"assigneeId": "user-1"})

    def test_accepts_my_literal_id(self):
        calls = []
        cli.cmd_issue_update(self._args(assignee="user-1"), ENV, post=self._post(calls))
        self.assertEqual(calls[-1][1]["input"], {"assigneeId": "user-1"})

    def test_refuses_assigning_to_someone_else(self):
        with self.assertRaisesRegex(cli.LinearError, "only the configured assignee"):
            cli.cmd_issue_update(self._args(assignee="user-2"), ENV, post=self._post([]))

    def test_refuses_issue_assigned_to_someone_else(self):
        with self.assertRaisesRegex(cli.LinearError, "already assigned"):
            cli.cmd_issue_update(self._args(), ENV,
                                 post=self._post([], assignee={"id": "user-2"}))

    def test_is_a_no_op_when_already_mine(self):
        calls = []
        out = cli.cmd_issue_update(self._args(), ENV,
                                   post=self._post(calls, assignee={"id": "user-1"}))
        self.assertEqual(out, {"id": "STU-1", "success": True, "unchanged": True})
        self.assertFalse(any("issueUpdate" in q for q, _ in calls))

    def test_refuses_outside_team_or_project(self):
        with self.assertRaisesRegex(cli.LinearError, "outside the configured team"):
            cli.cmd_issue_update(self._args(), ENV, post=self._post([], team="other"))
        with self.assertRaisesRegex(cli.LinearError, "outside the configured project"):
            cli.cmd_issue_update(self._args(), ENV, post=self._post([], project="other"))

    def test_refuses_other_changes_in_the_same_call(self):
        for extra in ({"priority": 1}, {"add_label": ["agent:spec"]}, {"title": "T"},
                      {"append_description": "x"}, {"state": "Todo"}):
            with self.assertRaisesRegex(cli.LinearError, "on its own"):
                cli.cmd_issue_update(self._args(**extra), ENV, post=self._post([]))

    def test_parser_accepts_assignee(self):
        args = cli._build_parser().parse_args(["issue-update", "STU-1", "--assignee", "me"])
        self.assertEqual(args.assignee, "me")


class TestWriteVerbs(unittest.TestCase):
    def test_label_ensure_returns_existing(self):
        cap = {"response": {"issueLabels": {"nodes": [
            {"id": "l1", "name": "agent:build"}]}}}
        args = types.SimpleNamespace(name="agent:build")
        out = cli.cmd_label_ensure(args, ENV, post=fake_post(cap))
        self.assertEqual(out, {"name": "agent:build", "id": "l1", "created": False})

    def test_labels_list_returns_names_and_ids(self):
        cap = {"response": {"issueLabels": {"nodes": [
            {"id": "l1", "name": "agent:build", "parent": {"id": "group-1"}},
            {"id": "l2", "name": "agent:spec", "parent": {"id": "group-1"}}]}}}
        out = cli.cmd_labels_list(types.SimpleNamespace(), ENV, post=fake_post(cap))
        self.assertEqual(out, [{"id": "l1", "name": "agent:build"},
                               {"id": "l2", "name": "agent:spec"}])

    def test_labels_init_creates_only_missing(self):
        def post(query, variables, env):
            if "issueLabels(" in query:            # the list query
                return {"issueLabels": {"nodes": [
                    {"id": "l1", "name": "agent:build"}]}}
            return {"issueLabelCreate": {"issueLabel":     # create mutation
                    {"id": "new", "name": variables["input"]["name"]}}}
        out = cli.cmd_labels_init(types.SimpleNamespace(), ENV, post=post)
        self.assertEqual(out["existing"], ["agent:build"])
        self.assertNotIn("agent:build", out["created"])
        self.assertEqual(set(out["created"]),
                         set(cli.AGENT_LABELS) - {"agent:build"})

    def test_issue_update_fails_when_label_missing(self):
        # A missing label must raise, not silently no-op — otherwise the
        # `agent:claimed` concurrency lock can fail open.
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": [
                    {"id": "l1", "name": "agent:build"}]}}
            if "issueUpdate(" in query:
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            cycle=None, add_label=["agent:claimed"], remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, ENV, post=post)

    def test_issue_update_enforces_single_position_label(self):
        # Adding agent:pr-open to an issue that still carries agent:specced must
        # persist only pr-open (+ non-position labels) — the engine drops the
        # superseded specced even though the caller forgot to remove it.
        sent = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": [
                    {"id": "lt", "name": "agent:triaged"},
                    {"id": "ls", "name": "agent:specced"},
                    {"id": "lp", "name": "agent:pr-open"}]}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "lt", "name": "agent:triaged"},
                    {"id": "ls", "name": "agent:specced"}]}}}
            if "issueUpdate(" in query:
                sent["ids"] = variables["input"]["labelIds"]
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=["agent:pr-open"], remove_label=None)
        cli.cmd_issue_update(args, ENV, post=post)
        self.assertEqual(set(sent["ids"]), {"lt", "lp"})   # specced (ls) dropped

    def test_issue_update_replaces_existing_exclusive_group_sibling(self):
        # Linear label groups permit one child per issue. A human granting the
        # build gate must replace the grouped specced breadcrumb atomically.
        sent = {}

        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issueLabels(" in query:
                grouped = "parent { id }" in query
                parent = {"id": "agent-group"} if grouped else None
                return {"issueLabels": {"nodes": [
                    {"id": "lb", "name": "agent:build", "parent": parent},
                    {"id": "ls", "name": "agent:specced", "parent": parent},
                    {"id": "lt", "name": "agent:triaged", "parent": None},
                    {"id": "li", "name": "Improvement", "parent": None},
                    {"id": "li-shadow", "name": "Improvement", "parent": None}]}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "ls", "name": "agent:specced"},
                    {"id": "lt", "name": "agent:triaged"},
                    {"id": "li", "name": "Improvement"}]}}}
            if "issueUpdate(" in query:
                sent["ids"] = variables["input"]["labelIds"]
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            raise AssertionError(query)

        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=["agent:build"],
            remove_label=["agent:spec", "agent:revise"])

        cli.cmd_issue_update(args, ENV, post=post)

        self.assertEqual(set(sent["ids"]), {"lb", "lt", "li"})

    def test_issue_update_replaces_group_sibling_from_later_catalog_page(self):
        sent = {}

        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "issueLabels(" in query:
                if variables.get("after") is None:
                    return {"issueLabels": {
                        "nodes": [{"id": "li", "name": "Improvement", "parent": None}],
                        "pageInfo": {"hasNextPage": True, "endCursor": "labels-page-2"}}}
                return {"issueLabels": {
                    "nodes": [
                        {"id": "lb", "name": "agent:build",
                         "parent": {"id": "agent-group"}},
                        {"id": "ls", "name": "agent:specced",
                         "parent": {"id": "agent-group"}},
                    ],
                    "pageInfo": {"hasNextPage": False, "endCursor": None}}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "ls", "name": "agent:specced"},
                    {"id": "li", "name": "Improvement"}]}}}
            if "issueUpdate(" in query:
                sent["ids"] = variables["input"]["labelIds"]
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            raise AssertionError(query)

        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=["agent:build"],
            remove_label=["agent:spec", "agent:revise"])

        cli.cmd_issue_update(args, ENV, post=post)

        self.assertEqual(set(sent["ids"]), {"lb", "li"})

    def test_loop_cannot_grant_human_gate_label(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [{"id": "ls", "name": "agent:specced"}]}}}
            raise AssertionError("gate grant should be refused before mutation")
        env = dict(ENV, CADENCE_STAGE="spec")
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=["agent:build"], remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, env, post=post)

    def test_blank_stage_cannot_bypass_gate_removal_guard(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            raise AssertionError("blank-stage removal should be refused before mutation")
        env = dict(ENV, CADENCE_STAGE="")
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=None, remove_label=["agent:spec"])
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, env, post=post)

    def test_autonomous_advance_can_grant_gate_on_auto_issue(self):
        sent = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "la", "name": "agent:auto"},
                    {"id": "ls", "name": "agent:specced"}]}}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": [
                    {"id": "la", "name": "agent:auto"},
                    {"id": "ls", "name": "agent:specced"},
                    {"id": "lb", "name": "agent:build"}]}}
            if "issueUpdate(" in query:
                sent["ids"] = variables["input"]["labelIds"]
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            raise AssertionError(query)
        env = dict(ENV, CADENCE_STAGE="advance", AUTONOMOUS="on")
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type=None, cycle=None, add_label=["agent:build"], remove_label=None)
        cli.cmd_issue_update(args, env, post=post)
        self.assertEqual(set(sent["ids"]), {"la", "ls", "lb"})

    def test_completing_an_issue_strips_agent_labels(self):
        # closing to a completed-type state clears every agent:* label but keeps
        # user labels — no separate label sweep needed after "Set as merged".
        sent = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "workflowStates(" in query:
                return {"workflowStates": {"nodes": [
                    {"id": "done", "name": "Done", "type": "completed"}]}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": []}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "lp", "name": "agent:pr-open"},
                    {"id": "lt", "name": "agent:triaged"},
                    {"id": "lb", "name": "Bug"}]}}}
            if "issueUpdate(" in query:
                sent["ids"] = variables["input"]["labelIds"]
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type="completed", cycle=None, add_label=None, remove_label=None)
        cli.cmd_issue_update(args, ENV, post=post)
        self.assertEqual(sent["ids"], ["lb"])   # only the non-agent label survives

    def test_completing_pr_open_issue_removes_its_worktree(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "workflowStates(" in query:
                return {"workflowStates": {"nodes": [
                    {"id": "done", "name": "Done", "type": "completed"}]}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": []}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "lp", "name": "agent:pr-open"},
                    {"id": "lb", "name": "Bug"}]}}}
            if "issueUpdate(" in query:
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="STU-1", priority=None, title=None, estimate=None, state=None,
            state_type="completed", cycle=None, add_label=None,
            remove_label=["agent:pr-open"])
        with mock.patch.object(cli, "_remove_worktree") as remove:
            cli.cmd_issue_update(args, ENV, post=post)
        remove.assert_called_once_with("stu-1", ENV)

    def test_failed_terminal_issue_update_does_not_remove_worktree(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "workflowStates(" in query:
                return {"workflowStates": {"nodes": [
                    {"id": "done", "name": "Done", "type": "completed"}]}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": []}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "lp", "name": "agent:pr-open"}]}}}
            if "issueUpdate(" in query:
                return {"issueUpdate": {"success": False, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="STU-1", priority=None, title=None, estimate=None, state=None,
            state_type="completed", cycle=None, add_label=None,
            remove_label=["agent:pr-open"])
        with mock.patch.object(cli, "_remove_worktree") as remove:
            with self.assertRaises(cli.LinearError):
                cli.cmd_issue_update(args, ENV, post=post)
        remove.assert_not_called()

    def test_completing_revised_issue_removes_its_worktree(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "workflowStates(" in query:
                return {"workflowStates": {"nodes": [
                    {"id": "done", "name": "Done", "type": "completed"}]}}
            if "issueLabels(" in query:
                return {"issueLabels": {"nodes": []}}
            if "labels{ nodes{ id name } }" in query:
                return {"issue": {"labels": {"nodes": [
                    {"id": "lr", "name": "agent:revised"},
                    {"id": "lb", "name": "Bug"}]}}}
            if "issueUpdate(" in query:
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="STU-1", priority=None, title=None, estimate=None, state=None,
            state_type="completed", cycle=None, add_label=None,
            remove_label=["agent:revised"])
        with mock.patch.object(cli, "_remove_worktree") as remove:
            cli.cmd_issue_update(args, ENV, post=post)
        remove.assert_called_once_with("stu-1", ENV)

    def test_issue_update_rejects_empty_payload(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            cycle=None, add_label=None, remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, ENV, post=post)

    def test_issue_update_state_type_resolves_completed_state(self):
        # The "Set as merged" click and the triage back-fill move an issue to the
        # done state by TYPE, not name — the name varies per workspace.
        seen = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "workflowStates(" in query:
                return {"workflowStates": {"nodes": [
                    {"id": "s-todo", "name": "Todo", "type": "started"},
                    {"id": "s-done", "name": "Merged", "type": "completed"}]}}
            if "issueUpdate(" in query:
                seen["stateId"] = variables["input"].get("stateId")
                return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
            return {"issue": {"labels": {"nodes": []}}}
        args = types.SimpleNamespace(
            id="i1", priority=None, title=None, estimate=None, state=None,
            state_type="completed", cycle=None, add_label=None, remove_label=None)
        out = cli.cmd_issue_update(args, ENV, post=post)
        self.assertTrue(out["success"])
        self.assertEqual(seen["stateId"], "s-done")

    def test_issue_comment(self):
        seen = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            seen["body"] = variables["input"]["body"]
            return {"commentCreate": {"success": True, "comment": {"id": "c1"}}}
        args = types.SimpleNamespace(id="i1", body="hello")
        out = cli.cmd_issue_comment(args, ENV, post=post)
        self.assertTrue(out["success"])
        self.assertEqual(seen["body"], "hello")

    def test_issue_comment_body_file(self):
        seen = {}
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            seen["body"] = variables["input"]["body"]
            return {"commentCreate": {"success": True, "comment": {"id": "c1"}}}
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write("## Spec\n\nlong body\n")
            path = fh.name
        try:
            out = cli.cmd_issue_comment(types.SimpleNamespace(id="i1", body=None, body_file=path),
                                        ENV, post=post)
        finally:
            os.unlink(path)
        self.assertTrue(out["success"])
        self.assertEqual(seen["body"], "## Spec\n\nlong body\n")

    def test_issue_comment_needs_exactly_one_body_source(self):
        post = lambda q, v, e: {"issue": {"team": {"id": "team-1"}, "project": {"id": "proj-1"},
                                          "assignee": {"id": "user-1"}}}
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_comment(types.SimpleNamespace(id="i1", body=None, body_file=None), ENV, post=post)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_comment(types.SimpleNamespace(id="i1", body="x", body_file="/tmp/x"), ENV, post=post)

    def test_issue_relate_maps_type(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            self.assertEqual(variables["input"]["type"], "duplicate")
            return {"issueRelationCreate": {"success": True}}
        args = types.SimpleNamespace(a="i1", b="i2", type="duplicate")
        out = cli.cmd_issue_relate(args, ENV, post=post)
        self.assertTrue(out["success"])

    def test_issue_update_rejects_out_of_scope(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-2"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
        args = types.SimpleNamespace(
            id="i1", priority=1, title=None, estimate=None, state=None,
            cycle=None, add_label=None, remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, ENV, post=post)

    def test_issue_comment_rejects_out_of_scope(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-2"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            return {"commentCreate": {"success": True, "comment": {"id": "c1"}}}
        args = types.SimpleNamespace(id="i1", body="x")
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_comment(args, ENV, post=post)

    def test_issue_relate_rejects_out_of_scope_endpoint(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                ok = {"issue": {"team": {"id": "team-1"},
                                "project": {"id": "proj-1"},
                                "assignee": {"id": "user-1"}}}
                bad = {"issue": {"team": {"id": "team-2"},
                                 "project": {"id": "proj-1"},
                                 "assignee": {"id": "user-1"}}}
                return ok if variables["id"] == "i1" else bad
            return {"issueRelationCreate": {"success": True}}
        args = types.SimpleNamespace(a="i1", b="i2", type="related")
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_relate(args, ENV, post=post)

    def test_issue_update_rejects_wrong_assignee(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-2"}}}
            return {"issueUpdate": {"success": True, "issue": {"id": "i1"}}}
        args = types.SimpleNamespace(
            id="i1", priority=1, title=None, estimate=None, state=None,
            cycle=None, add_label=None, remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, ENV, post=post)

    def test_issue_update_requires_project_scope(self):
        env = dict(ENV)
        env["LINEAR_PROJECT_ID"] = ""
        args = types.SimpleNamespace(
            id="i1", priority=1, title=None, estimate=None, state=None,
            cycle=None, add_label=None, remove_label=None)
        with self.assertRaises(cli.LinearError):
            cli.cmd_issue_update(args, env, post=lambda *a: {})

    def test_doc_upsert_rejects_mismatched_document_issue(self):
        def post(query, variables, env):
            if "team { id } project" in query:
                return {"issue": {"team": {"id": "team-1"},
                                  "project": {"id": "proj-1"},
                                  "assignee": {"id": "user-1"}}}
            if "document(id:" in query:
                return {"document": {"id": "doc-1",
                                     "issue": {"id": "other",
                                               "team": {"id": "team-1"},
                                               "project": {"id": "proj-1"},
                                               "assignee": {"id": "user-1"}}}}
            return {"documentUpdate": {"success": True,
                                       "document": {"id": "doc-1", "url": "u"}}}
        args = types.SimpleNamespace(
            issue="i1", title="Spec", body="Body", doc_id="doc-1")
        with self.assertRaises(cli.LinearError):
            cli.cmd_doc_upsert(args, ENV, post=post)


class TestGraphqlErrors(unittest.TestCase):
    def test_non_json_response_raises_linear_error(self):
        # A 2xx with a non-JSON body (e.g. a WAF/CDN HTML page) must surface as the
        # adapter's normal LinearError, not a raw JSONDecodeError traceback.
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"<html>Access Denied</html>"

        orig = cli.urllib.request.urlopen
        cli.urllib.request.urlopen = lambda req, timeout=None: FakeResp()
        try:
            with self.assertRaises(cli.LinearError):
                cli.graphql("{ viewer { id } }", {}, ENV)
        finally:
            cli.urllib.request.urlopen = orig


class _Resp:
    def __init__(self, body):
        self._body = body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


class TestGraphqlRetry(unittest.TestCase):
    def setUp(self):
        self._orig_urlopen = cli.urllib.request.urlopen
        self._orig_sleep = cli.time.sleep
        self.slept = []
        cli.time.sleep = lambda s: self.slept.append(s)

    def tearDown(self):
        cli.urllib.request.urlopen = self._orig_urlopen
        cli.time.sleep = self._orig_sleep

    def test_retries_once_then_succeeds_honouring_retry_after(self):
        calls = []

        def fake(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise cli.urllib.error.HTTPError(
                    "u", 429, "rate", {"Retry-After": "7"}, io.BytesIO(b""))
            return _Resp(json.dumps({"data": {"ok": True}}))

        cli.urllib.request.urlopen = fake
        out = cli.graphql("{ x }", {}, ENV)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.slept, [7])  # numeric Retry-After honoured

    def test_gives_up_after_three_attempts(self):
        calls = []

        def fake(req, timeout=None):
            calls.append(1)
            raise cli.urllib.error.HTTPError("u", 500, "err", {}, io.BytesIO(b"err body"))

        cli.urllib.request.urlopen = fake
        with self.assertRaises(cli.LinearError):
            cli.graphql("{ x }", {}, ENV)
        self.assertEqual(len(calls), 3)          # 3 attempts total
        self.assertEqual(len(self.slept), 2)     # slept between them, not after the last

    def test_non_retryable_status_fails_immediately(self):
        calls = []

        def fake(req, timeout=None):
            calls.append(1)
            raise cli.urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"bad body"))

        cli.urllib.request.urlopen = fake
        with self.assertRaises(cli.LinearError):
            cli.graphql("{ x }", {}, ENV)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.slept, [])

    def test_retry_after_is_capped(self):
        calls = []

        def fake(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise cli.urllib.error.HTTPError(
                    "u", 429, "rate", {"Retry-After": "9999"}, io.BytesIO(b""))
            return _Resp(json.dumps({"data": {"ok": True}}))

        cli.urllib.request.urlopen = fake
        cli.graphql("{ x }", {}, ENV)
        self.assertEqual(self.slept, [cli._MAX_RETRY_DELAY])  # not 9999

    def test_network_error_retries_then_raises(self):
        calls = []

        def fake(req, timeout=None):
            calls.append(1)
            raise cli.urllib.error.URLError("boom")

        cli.urllib.request.urlopen = fake
        with self.assertRaises(cli.LinearError):
            cli.graphql("{ x }", {}, ENV)
        self.assertEqual(len(calls), 3)


class TestAgentLabelVocabulary(unittest.TestCase):
    def test_roadmap_labels_are_in_the_init_set(self):
        self.assertIn("agent:proposed", cli.AGENT_LABELS)
        self.assertIn("agent:later", cli.AGENT_LABELS)


if __name__ == "__main__":
    unittest.main()
