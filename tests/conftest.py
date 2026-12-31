import pytest

from omni_markitdown.utils import models


@pytest.fixture
def real_models(monkeypatch):
    """--download-models で入れた本物のモデルを使う。無ければテストを飛ばす"""
    monkeypatch.delenv("OMNI_MODELS_DIR", raising=False)
    if not (models.ready("layout") and models.ready("table")):
        pytest.skip("モデルが無い（omni-markitdown --download-models）")


@pytest.fixture(autouse=True)
def _no_models(monkeypatch, tmp_path_factory, request):
    """手元にモデルがあるかどうかで、ほかのテストの結果が変わらないようにする"""
    if "real_models" not in request.fixturenames:
        monkeypatch.setenv("OMNI_MODELS_DIR", str(tmp_path_factory.mktemp("no_models")))
