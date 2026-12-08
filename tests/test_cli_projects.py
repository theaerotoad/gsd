from argparse import Namespace
import pytest

import gsd


def test_project_reorder_is_per_user_local(fake_cli):
    """project_reorder writes only the acting user's rows; shared
    projects.child_order is never touched."""
    pid = fake_cli.add_project("ReorderMe", child_order=5)
    fake_cli.sync_commands([
        {"type": "project_reorder", "args": {"id": pid, "sort_key": 7.5}}
    ])

    row = fake_cli.query(f"SELECT sort_key FROM project_view_orders WHERE user_id = '{fake_cli.user_id}'")[0]
    assert row["sort_key"] == 7.5
    shared = fake_cli.query(f"SELECT child_order FROM projects WHERE id = '{pid}'")[0]
    assert shared["child_order"] == 5


def test_quoted_project_with_space(fake_cli, capsys):
    pid = fake_cli.add_project("TSS Business")
    gsd.cmd_add(Namespace(text=['Review contract #"TSS Business"']))
    out = capsys.readouterr().out

    row = fake_cli.query("SELECT content, project_id FROM items ORDER BY rowid DESC LIMIT 1")[0]
    assert row["content"] == "Review contract"
    assert row["project_id"] == pid
    assert "NEW project created" not in out


def test_underscore_matches_space(fake_cli, capsys):
    pid = fake_cli.add_project("Multi Word")
    gsd.cmd_add(Namespace(text=["Draft memo #Multi_Word"]))
    out = capsys.readouterr().out

    row = fake_cli.query("SELECT content, project_id FROM items ORDER BY rowid DESC LIMIT 1")[0]
    assert row["content"] == "Draft memo"
    assert row["project_id"] == pid
    assert "NEW project created" not in out


def test_exact_beats_normalised(fake_cli, capsys):
    pid_space = fake_cli.add_project("TSS Business")
    pid_under = fake_cli.add_project("TSS_Business")

    gsd.cmd_add(Namespace(text=["Task A #TSS_Business"]))
    row_a = fake_cli.query("SELECT project_id FROM items WHERE content = 'Task A'")[0]
    assert row_a["project_id"] == pid_under

    gsd.cmd_add(Namespace(text=['Task B #"TSS Business"']))
    row_b = fake_cli.query("SELECT project_id FROM items WHERE content = 'Task B'")[0]
    assert row_b["project_id"] == pid_space


def test_path_creates_nested(fake_cli, capsys):
    work_id = "00000000-0000-0000-0000-000000000002"
    gsd.cmd_add(Namespace(text=["Plan Q1 #Work/NewSub"]))
    out = capsys.readouterr().out

    assert "NEW project created: #NewSub" in out
    sub = fake_cli.query("SELECT id, name, parent_id FROM projects WHERE name = 'NewSub'")[0]
    assert sub["parent_id"] == work_id
    item = fake_cli.query("SELECT project_id FROM items WHERE content = 'Plan Q1'")[0]
    assert item["project_id"] == sub["id"]


def test_path_missing_parent_exit_1(fake_cli, capsys):
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_add(Namespace(text=["Orphan task #GhostParent/NewSub"]))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "Parent '#GhostParent' not found" in out


def test_hash_number_stays_in_title(fake_cli, capsys):
    zkid_id = fake_cli.add_project("ZKid")
    gsd.cmd_add(Namespace(text=["Fix issue #123 in parser #ZKid"]))
    out = capsys.readouterr().out

    row = fake_cli.query("SELECT content, project_id FROM items ORDER BY rowid DESC LIMIT 1")[0]
    assert row["content"] == "Fix issue #123 in parser"
    assert row["project_id"] == zkid_id
    bad_projs = fake_cli.query("SELECT * FROM projects WHERE name = '123'")
    assert bad_projs == []
    assert "NEW project created" not in out


def test_proj_add_duplicate_refused(fake_cli, capsys):
    fake_cli.add_project("TSS Business")
    fake_cli.add_project("Other")

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_proj(Namespace(proj_cmd="add", name=["TSS_Business"], parent=None))
    assert exc.value.code == 1
    assert fake_cli.sent == []
    assert "already exists" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc2:
        gsd.cmd_proj(Namespace(proj_cmd="mod", name="Other", text=["tss-business"]))
    assert exc2.value.code == 1
    assert fake_cli.sent == []
    assert "already exists" in capsys.readouterr().out


def test_id_reference(fake_cli, capsys):
    p1 = fake_cli.add_project("TSS", proj_id="aaaa1111-0000-0000-0000-000000000001")
    p2 = fake_cli.add_project("TSS", proj_id="bbbb2222-0000-0000-0000-000000000002")

    # Ambiguous by name suggests #id:xxxx
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_add(Namespace(text=["Ambig task #TSS"]))
    assert exc.value.code == 1
    ambig_out = capsys.readouterr().out
    assert "ambiguous" in ambig_out
    assert "#id:aaaa1111" in ambig_out
    assert "#id:bbbb2222" in ambig_out

    # proj ls --ids displays both 8-char IDs
    gsd.cmd_proj(Namespace(proj_cmd="ls", ids=True))
    ls_out = capsys.readouterr().out
    assert "aaaa1111" in ls_out
    assert "bbbb2222" in ls_out

    # #id:<prefix> selects the exact project
    gsd.cmd_add(Namespace(text=[f"Targeted task #id:{p2[:8]}"]))
    row = fake_cli.query("SELECT project_id FROM items WHERE content = 'Targeted task'")[0]
    assert row["project_id"] == p2
    assert row["project_id"] != p1


def test_ls_quoted_filter(fake_cli, capsys):
    fake_cli.add_project("TSS")
    fake_cli.add_project("TSS Business")
    gsd.cmd_add(Namespace(text=["Plain TSS task #TSS"]))
    gsd.cmd_add(Namespace(text=['Biz task #"TSS Business"']))
    capsys.readouterr()

    gsd.cmd_ls(Namespace(filter='#"TSS Business"', flat=True))
    out = capsys.readouterr().out

    assert "Biz task" in out
    assert "Plain TSS task" not in out


def test_add_similar_resolves(fake_cli, capsys):
    pid = fake_cli.add_project("TSS Business")
    gsd.cmd_add(Namespace(text=["Follow up #tss-business"]))
    out = capsys.readouterr().out

    assert "NEW project created" not in out
    assert len(fake_cli.sent) == 1
    assert [c["type"] for c in fake_cli.sent[0]] == ["item_add"]
    row = fake_cli.query("SELECT project_id FROM items WHERE content = 'Follow up'")[0]
    assert row["project_id"] == pid


def test_proj_add_path_creates_nested_and_rejects_missing_parent(fake_cli, capsys):
    z_id = fake_cli.add_project("ZVerify")
    capsys.readouterr()

    # Valid path creates Child under ZVerify
    gsd.cmd_proj(Namespace(proj_cmd="add", name=["ZVerify/Child"], parent=None))
    out = capsys.readouterr().out
    assert "Project 'Child' created." in out
    assert "Parent [#ZVerify]" in out
    child = fake_cli.query("SELECT id, name, parent_id FROM projects WHERE name = 'Child'")[0]
    assert child["parent_id"] == z_id

    # Leading '#' path also works
    gsd.cmd_proj(Namespace(proj_cmd="add", name=["#ZVerify/Child2"], parent=None))
    child2 = fake_cli.query("SELECT id, name, parent_id FROM projects WHERE name = 'Child2'")[0]
    assert child2["parent_id"] == z_id

    # Missing intermediate parent fails with exit 1 and sends nothing
    fake_cli.sent.clear()
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_proj(Namespace(proj_cmd="add", name=["ZVerify/Ghost/Deep"], parent=None))
    assert exc.value.code == 1
    assert fake_cli.sent == []
    assert "Parent '#Ghost' not found" in capsys.readouterr().out


def test_proj_ls_ids_disambiguates_colliding_prefixes(fake_cli, capsys):
    # System seeds Personal (...0001) and Work (...0002) both start with 00000000
    gsd.cmd_proj(Namespace(proj_cmd="ls", ids=True, json=False))
    out = capsys.readouterr().out

    assert "00000000-0000-0000-0000-000000000001" in out
    assert "00000000-0000-0000-0000-000000000002" in out


def test_ls_project_path_filter(fake_cli, capsys):
    work_id = "00000000-0000-0000-0000-000000000002"
    personal_id = "00000000-0000-0000-0000-000000000001"
    work_sub = fake_cli.add_project("RTSub", parent_id=work_id)
    fake_cli.add_project("Leaf", parent_id=work_sub)
    fake_cli.add_project("RTSub", parent_id=personal_id)

    gsd.cmd_add(Namespace(text=["nested test #Work/RTSub"]))
    gsd.cmd_add(Namespace(text=["leaf test #Work/RTSub/Leaf"]))
    gsd.cmd_add(Namespace(text=["personal twin #Personal/RTSub"]))
    capsys.readouterr()

    # Exact path filter matches only #Work/RTSub
    gsd.cmd_ls(Namespace(filter="#Work/RTSub", flat=True, json=False))
    out = capsys.readouterr().out
    assert "nested test" in out
    assert "leaf test" not in out
    assert "personal twin" not in out

    # Recursive path filter matches #Work/RTSub and its descendants, not #Personal/RTSub
    gsd.cmd_ls(Namespace(filter="##Work/RTSub", flat=True, json=False))
    rec_out = capsys.readouterr().out
    assert "nested test" in rec_out
    assert "leaf test" in rec_out
    assert "personal twin" not in rec_out

    # Key-value path filter works the same way
    gsd.cmd_ls(Namespace(filter="project: Work/RTSub", flat=True, json=False))
    kv_out = capsys.readouterr().out
    assert "nested test" in kv_out
    assert "personal twin" not in kv_out


# ---------------------------------------------------------------- R5: messages use resolved names


def test_proj_rm_by_id_prints_name(fake_cli, capsys):
    pid = fake_cli.add_project("ZQTemp", proj_id="99998888-0000-0000-0000-0000000000aa")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_proj(Namespace(proj_cmd="rm", name=f"#id:{pid[:8]}", force=False, dry_run=False))
    out = capsys.readouterr().out
    assert "Project 'ZQTemp' deleted." in out
    assert "id:99998888" not in out


def test_add_by_id_prints_name(fake_cli, capsys):
    pid = fake_cli.add_project("ZQTarget", proj_id="99997777-0000-0000-0000-0000000000bb")
    capsys.readouterr()

    gsd.cmd_add(Namespace(text=[f"by id task #id:{pid[:8]}"]))
    out = capsys.readouterr().out
    assert "Project [#ZQTarget]" in out
    assert "id:99997777" not in out


def test_add_underscore_prints_real_name(fake_cli, capsys):
    fake_cli.add_project("Z Space Proj")
    capsys.readouterr()

    gsd.cmd_add(Namespace(text=["sp task #Z_Space_Proj"]))
    out = capsys.readouterr().out
    assert "Project [#Z Space Proj]" in out


def test_add_nested_by_path_prints_path(fake_cli, capsys):
    parent_id = fake_cli.add_project("ZQParent")
    fake_cli.add_project("ZQChild", parent_id=parent_id)
    capsys.readouterr()

    gsd.cmd_add(Namespace(text=["nested task #ZQParent/ZQChild"]))
    out = capsys.readouterr().out
    assert "Project [#ZQParent/ZQChild]" in out


# ---------------------------------------------------------------- R6: inbox excluded from #id: hints


def test_id_prefix_hint_excludes_inbox(fake_cli, capsys):
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_add(Namespace(text=["x #id:00000000"]))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "00000000-0000-0000-0000-000000000001" in out
    assert "00000000-0000-0000-0000-000000000002" in out
    assert "00000000-0000-0000-0000-000000000000" not in out


# ---------------------------------------------------------------- R7: priority diff format


# ---------------------------------------------------------------- proj add/mod --dry-run


def test_proj_mod_dry_run_trailing_flag(fake_cli, capsys):
    """A trailing --dry-run REMAINDER token must not become part of the name."""
    pid = fake_cli.add_project("OldName")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_proj(Namespace(proj_cmd="mod", name="OldName", text=["NewName", "--dry-run"], dry_run=False))
    out = capsys.readouterr().out

    assert fake_cli.sent == []
    assert "[DRY RUN]" in out
    assert "project_update" in out
    row = fake_cli.query(f"SELECT name FROM projects WHERE id = '{pid}'")[0]
    assert row["name"] == "OldName"


def test_proj_mod_dry_run_native_flag(fake_cli, capsys):
    pid = fake_cli.add_project("OldName2")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_proj(Namespace(proj_cmd="mod", name="OldName2", text=["NewName2"], dry_run=True))
    out = capsys.readouterr().out

    assert fake_cli.sent == []
    assert "[DRY RUN]" in out
    row = fake_cli.query(f"SELECT name FROM projects WHERE id = '{pid}'")[0]
    assert row["name"] == "OldName2"


def test_proj_mod_rename_sends_update(fake_cli, capsys):
    pid = fake_cli.add_project("RealRename")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_proj(Namespace(proj_cmd="mod", name="RealRename", text=["RenamedOk"], dry_run=False))
    out = capsys.readouterr().out

    assert len(fake_cli.sent) == 1
    assert [c["type"] for c in fake_cli.sent[0]] == ["project_update"]
    assert "[DRY RUN]" not in out
    row = fake_cli.query(f"SELECT name FROM projects WHERE id = '{pid}'")[0]
    assert row["name"] == "RenamedOk"


def test_proj_add_dry_run_sends_nothing(fake_cli, capsys):
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_proj(Namespace(proj_cmd="add", name=["GhostProj"], parent=None, dry_run=True))
    out = capsys.readouterr().out

    assert fake_cli.sent == []
    assert "[DRY RUN]" in out
    assert "project_add" in out
    rows = fake_cli.query("SELECT * FROM projects WHERE name = 'GhostProj'")
    assert rows == []


def test_ls_unknown_filter_key_errors(fake_cli, capsys):
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_ls(Namespace(filter="assignee:bob", flat=True, json=False))
    assert exc.value.code == 1
    assert "Unknown filter 'assignee:'" in capsys.readouterr().out


def test_ls_fallback_warns_but_plain_search_does_not(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["report Q3 & Q4"]))
    capsys.readouterr()

    # Unparseable query (dangling '&'): text-search fallback + visible warning.
    # The fallback searches the whole string, which still matches here.
    gsd.cmd_ls(Namespace(filter="report Q3 &", flat=True, json=False))
    out = capsys.readouterr().out
    assert "Warning: query could not be parsed" in out
    assert "report Q3 & Q4" in out

    capsys.readouterr()
    # Plain keyword: normal content search, no warning
    gsd.cmd_ls(Namespace(filter="Q4", flat=True, json=False))
    out = capsys.readouterr().out
    assert "Warning" not in out
    assert "report Q3 & Q4" in out


def test_ls_fallback_warning_in_json(fake_cli, capsys):
    import json
    gsd.cmd_ls(Namespace(filter="nothingmatches&", flat=True, json=True))
    data = json.loads(capsys.readouterr().out)
    assert data["tasks"] == []
    assert "warning" in data
    assert "could not be parsed" in data["warning"]


def test_mod_priority_diff_format(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["Some task p4"]))
    item_id = fake_cli.query("SELECT id FROM items ORDER BY rowid DESC LIMIT 1")[0]["id"]
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["p2"], json=False, dry_run=False))
    out = capsys.readouterr().out
    assert "Priority [p4 -> p2]" in out