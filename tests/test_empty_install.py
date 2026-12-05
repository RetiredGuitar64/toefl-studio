from app import config, create_app


def test_first_launch_without_private_materials(tmp_path, monkeypatch):
    monkeypatch.setenv("TOEFL_DATABASE", str(tmp_path / "practice.db"))
    monkeypatch.setenv("TOEFL_XIANYU_DIR", str(tmp_path / "materials"))
    monkeypatch.setattr(config, "bank_source", lambda: tmp_path / "missing.json")
    client = create_app().test_client()
    assert client.get("/").status_code == 200
    assert client.get("/api/exams").json["exams"] == []
    page = client.get("/library")
    assert page.status_code == 200
    assert b'href="/library/xianyu"' not in page.data
