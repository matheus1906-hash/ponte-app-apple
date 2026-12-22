from ponte.cli import main


def test_devices(manager, capsys):
    assert main(["devices"], manager=manager) == 0
    assert "iPhone Teste" in capsys.readouterr().out


def test_ls_default_home(manager, capsys):
    assert main(["ls"], manager=manager) == 0
    out = capsys.readouterr().out
    assert "100APPLE/" in out and "Vazia/" in out


def test_pull_and_push_roundtrip(manager, tmp_path, capsys):
    out = tmp_path / "baixados"
    assert main(["pull", "/DCIM/100APPLE", str(out), "-q", "--verify", "hash"], manager=manager) == 0
    assert len(list((out / "100APPLE").iterdir())) == 6
    assert main(["push", str(out / "100APPLE" / "IMG_0000.JPG"), "/Documents", "--app", "com.t.app", "-q"],
                manager=manager) == 0
    capsys.readouterr()
    main(["ls", "/Documents", "--app", "com.t.app"], manager=manager)
    assert "IMG_0000.JPG" in capsys.readouterr().out


def test_errors_are_friendly(manager, capsys, tmp_path):
    assert main(["ls", "/nao-existe"], manager=manager) == 2
    assert "Erro:" in capsys.readouterr().err
    assert main(["push", str(tmp_path / "nada.txt"), "/"], manager=manager) == 2
    assert main(["ls", "--udid", "XYZ"], manager=manager) == 2


def test_push_parent_folder_is_a_friendly_error(manager, capsys):
    assert main(["push", "..", "/"], manager=manager) == 2
    assert "Erro:" in capsys.readouterr().err
