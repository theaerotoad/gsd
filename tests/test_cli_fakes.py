from argparse import Namespace
import gsd


def test_roundtrip_add_then_ls(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["Buy milk #P p1"]))
    capsys.readouterr()

    gsd.cmd_ls(Namespace(filter="#P", flat=True))
    out = capsys.readouterr().out

    assert "Buy milk" in out
    assert "p1" in out
    assert "#P" in out