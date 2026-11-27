from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tenant_ledger.main import create_app
from tenant_ledger.service import provision_firm


@pytest.fixture()
def ledger(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/ledger.db")
    with TestClient(app) as client:
        factory = app.state.session_factory
        acme = provision_firm(factory, "Acme Advisory", with_support=True)
        globex = provision_firm(factory, "Globex Wealth")
        client.headers.update({"X-API-Key": acme["api_keys"]["advisor"]})
        yield SimpleNamespace(
            client=client,
            firm_id=acme["firm_id"],
            advisor_key=acme["api_keys"]["advisor"],
            support_key=acme["api_keys"]["support"],
            other_key=globex["api_keys"]["advisor"],
        )
