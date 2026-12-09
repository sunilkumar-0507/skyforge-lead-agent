import pytest

from skyforge import config, db, notify


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith(("SMTP_", "IMAP_", "MAIL_", "DASHBOARD_", "PUBLIC_URL", "REPORT_EMAIL")):
            monkeypatch.delenv(key, raising=False)
    st = config.Settings()
    st.database_url = f"sqlite:///{tmp_path / 'test.db'}"
    st.sender_email = "sunil@skyforge.test"
    st.sender_name = "Sunil"
    st.sender_address = "1 Test Road, Pune 411001, India"
    st.report_email = "owner@example.org"
    st.dashboard_password = "pw"
    st.public_url = "https://agent.skyforge.test"
    st.secret_key = "test-secret"
    st.targets_file = str(tmp_path / "targets.toml")
    (tmp_path / "targets.toml").write_text(
        'priority_niches = ["dental clinic"]\nallowed_countries = ["IN", "SG", "GB", "US"]\n'
        '[[search]]\nniche = "dental clinic"\nquery = "dental clinic"\ncities = ["Pune, India"]\n'
    )
    monkeypatch.setattr(config, "settings", st)
    db.init(st.database_url)
    sent = []
    monkeypatch.setattr(notify, "outbox", sent)
    yield st
