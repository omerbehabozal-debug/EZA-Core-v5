"""08A.10 — unsuitable cover heuristic (screenshots / UI chrome)."""
from backend.services.business_yansi.studio_media import is_unsuitable_cover_candidate


def test_unsuitable_cover_detects_screenshot_and_ui_tokens():
    assert is_unsuitable_cover_candidate(title="Homepage screenshot")
    assert is_unsuitable_cover_candidate(caption="Ekran görüntüsü — menü")
    assert is_unsuitable_cover_candidate(visible_text="File Edit View Help Settings Window")
    assert not is_unsuitable_cover_candidate(title="Wood kiln at dawn", caption="workshop")
