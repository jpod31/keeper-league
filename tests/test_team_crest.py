"""Team crests are served as a small WebP made from the 1024px PNG."""
import io
import os
import time

from PIL import Image

import blueprints.team as team_mod


def _png(path, colour=(200, 30, 30, 255)):
    Image.new("RGBA", (1024, 1024), colour).save(path, "PNG")


def test_crest_is_served_small_and_remade_when_changed(app, db, seed_data, tmp_path, monkeypatch):
    monkeypatch.setattr(team_mod, "LOGO_DIR", str(tmp_path))
    lg, tm = seed_data["league"].id, seed_data["team_a"].id
    png = tmp_path / f"team_{tm}.png"
    _png(png)
    c = app.test_client()

    r = c.get(f"/leagues/{lg}/team/{tm}/logo")
    assert r.status_code == 200 and r.mimetype == "image/webp"
    assert "max-age=3600" in r.headers.get("Cache-Control", "")
    im = Image.open(io.BytesIO(r.data))
    assert im.size == (team_mod.CREST_PX, team_mod.CREST_PX)
    assert len(r.data) < os.path.getsize(png)

    # a new crest replaces the small copy
    time.sleep(0.05)
    _png(png, (20, 200, 20, 255))
    os.utime(png, (time.time() + 5, time.time() + 5))
    r = c.get(f"/leagues/{lg}/team/{tm}/logo")
    assert Image.open(io.BytesIO(r.data)).convert("RGB").getpixel((10, 10))[1] > 150

    full = c.get(f"/leagues/{lg}/team/{tm}/logo?full=1")
    assert full.mimetype == "image/png" and Image.open(io.BytesIO(full.data)).size == (1024, 1024)
    assert c.get(f"/leagues/{lg}/team/999/logo").status_code == 404
