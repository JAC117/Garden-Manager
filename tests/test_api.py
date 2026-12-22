import sqlite3
from datetime import date, timedelta

import pytest

from app import database
from app.database import Database

TODAY = date.today()


def plant(client, bed, crop="tomato", spots=((30, 30),), **extra):
    body = {"bed_id": bed["id"], "crop_id": crop, "positions": [{"x_cm": x, "y_cm": y} for x, y in spots]} | extra
    return client.post("/api/plants", json=body)


# ---------------------------------------------------------------- crops


def test_supplied_crops_are_complete_and_consistent(client):
    crops = {c["id"]: c for c in client.get("/api/crops").json()}
    assert len(crops) >= 25
    for wanted in ("tomato capsicum chilli basil lettuce spinach silverbeet carrot beetroot broccoli zucchini "
                   "cucumber beans peas garlic onion strawberry coriander parsley").split():
        assert wanted in crops
    raw = {c["id"]: c for c in database.load_crop_file()["crops"]}
    required = {"id", "name", "family", "spacing_cm", "days_to_maturity", "sun", "water_needs", "sow_months",
                "transplant_months", "harvest_months", "companions", "antagonists", "notes"}
    for crop_id, crop in raw.items():
        assert required <= crop.keys()
        assert crop["sow_months"] or crop["transplant_months"]
        assert crop["harvest_months"]
        assert crop["sun"] in {"Full Sun", "Part Shade"} and crop["water_needs"] in {"Low", "Medium", "High"}
        assert not set(crop["companions"]) & set(crop["antagonists"])
        assert set(crops[crop_id]["companions"]) == set(crop["companions"])
        for other in crop["companions"]:
            assert crop_id in raw[other]["companions"]
        for other in crop["antagonists"]:
            assert crop_id in raw[other]["antagonists"]


def test_crop_edits_survive_restart_and_can_be_reset(make_client):
    with make_client() as client:
        edited = client.patch("/api/crops/tomato", json={"sow_months": [9, 8, 8], "companions": ["carrot"]}).json()
        assert edited["sow_months"] == [8, 9] and edited["is_edited"]
        basil = next(c for c in client.get("/api/crops").json() if c["id"] == "basil")
        assert "tomato" not in basil["companions"], "links are two-way"
    with make_client() as client:
        crops = {c["id"]: c for c in client.get("/api/crops").json()}
        assert crops["tomato"]["sow_months"] == [8, 9] and crops["tomato"]["companions"] == ["carrot"]
        assert not crops["basil"]["is_edited"] and "tomato" not in crops["basil"]["companions"]
        reset = client.post("/api/crops/tomato/reset").json()
        assert not reset["is_edited"] and "basil" in reset["companions"] and 7 in reset["sow_months"]


def test_custom_crop_lifecycle(client, bed):
    body = {"name": "Okra", "family": "Malvaceae", "spacing_cm": 45, "days_to_maturity": 65, "sun": "Full Sun",
            "water_needs": "Medium", "sow_months": [10, 11], "companions": ["basil"]}
    crop = client.post("/api/crops", json=body).json()
    assert crop["is_custom"] and crop["id"] == "custom_okra"
    assert client.post("/api/crops", json=body).json()["id"] == "custom_okra_2"
    assert plant(client, bed, crop["id"]).status_code == 201
    assert client.delete(f"/api/crops/{crop['id']}").status_code == 409
    assert client.delete("/api/crops/custom_okra_2").status_code == 204
    assert client.delete("/api/crops/tomato").status_code == 409


@pytest.mark.parametrize("change", [
    {"sow_months": [13]}, {"spacing_cm": 0}, {"name": None}, {"id": "x"}, {"companions": ["nope"]},
    {"companions": ["tomato"]}, {"companions": ["basil"], "antagonists": ["basil"]},
])
def test_bad_crop_edits_are_rejected(client, change):
    response = client.patch("/api/crops/tomato", json=change)
    assert response.status_code in {409, 422} and isinstance(response.json()["detail"], str)


# ---------------------------------------------------------------- beds and plants


def test_bed_rules(client, bed):
    assert client.post("/api/beds", json={"name": " ", "width_cm": 100, "length_cm": 120}).status_code == 422
    assert client.patch(f"/api/beds/{bed['id']}", json={"water_entity": "light.kitchen"}).status_code == 422
    plant(client, bed, spots=((90, 110),))
    refused = client.patch(f"/api/beds/{bed['id']}", json={"width_cm": 60})
    assert refused.status_code == 409 and "1 plant sits outside" in refused.json()["detail"]
    assert client.patch(f"/api/beds/{bed['id']}", json={"width_cm": 200}).json()["width_cm"] == 200
    assert client.get("/api/beds").json()[0]["length_cm"] == 120


def test_planting_rules_and_harvest_window(client, bed):
    planted = (TODAY - timedelta(days=10)).isoformat()
    seedling = plant(client, bed, planted_on=planted).json()[0]
    assert seedling["harvest_from"] == (date.fromisoformat(planted) + timedelta(days=120 - 45)).isoformat()
    seed = client.patch(f"/api/plants/{seedling['id']}", json={"method": "seed"}).json()
    assert seed["harvest_from"] == (date.fromisoformat(planted) + timedelta(days=120)).isoformat()
    assert plant(client, bed, "basil").status_code == 409, "spot taken"
    assert plant(client, bed, spots=((130, 10),)).status_code == 409, "outside the bed"
    entry, = client.get("/api/activity").json()["items"]
    assert entry["occurred_at"][:10] in {planted, (date.fromisoformat(planted) - timedelta(days=1)).isoformat()}
    # A row is all or nothing.
    assert plant(client, bed, "basil", spots=((10, 10), (30, 30))).status_code == 409
    assert len(client.get(f"/api/plants?bed_id={bed['id']}").json()) == 1
    moved = client.patch(f"/api/plants/{seedling['id']}", json={"x_cm": 50, "y_cm": 60}).json()
    assert (moved["x_cm"], moved["y_cm"]) == (50, 60)


def test_harvest_and_removal(client, bed):
    rows = plant(client, bed, "carrot", spots=((10, 10), (20, 10), (30, 10))).json()
    first = rows[0]["id"]
    client.post(f"/api/plants/{first}/harvest", json={"weight_g": 400})
    assert len(client.get("/api/plants").json()) == 3
    result = client.post(f"/api/plants/{first}/harvest", json={"weight_g": 900, "remove": True, "group": True}).json()
    assert result["affected"] == 3 and result["plant"]["archive_reason"] == "Harvested"
    assert client.get("/api/plants").json() == []
    assert len(client.get("/api/plants?archived=true").json()) == 3
    assert client.post(f"/api/plants/{first}/remove", json={}).status_code == 409
    types = [i["type"] for i in client.get("/api/activity").json()["items"]]
    assert types == ["removal", "harvest", "harvest", "planting"]


def test_deleting_a_mistake_corrects_the_log(client, bed):
    rows = plant(client, bed, "carrot", spots=((10, 10), (20, 10)), method="seed").json()
    client.delete(f"/api/plants/{rows[0]['id']}")
    entry, = client.get("/api/activity").json()["items"]
    assert entry["title"] == "Sowed Carrot" and entry["quantity"] == 1
    client.delete(f"/api/plants/{rows[1]['id']}")
    assert client.get("/api/activity").json()["items"] == []


def test_deleting_a_bed_keeps_its_history(client, bed):
    plant(client, bed)
    assert client.delete(f"/api/beds/{bed['id']}").status_code == 204
    entry = client.get("/api/activity").json()["items"][0]
    assert entry["bed_id"] is None and entry["bed_label"] == "North bed"


# ---------------------------------------------------------------- feeding


def feed(client, **extra):
    body = {"product": "Liquid seaweed", "feed_type": "liquid", "dose_amount": 10, "dose_per": 9,
            "interval_days": 14, "next_due": (TODAY - timedelta(days=3)).isoformat()} | extra
    return client.post("/api/feeds", json=body)


def test_feeding_schedule(client, bed, ha):
    assert feed(client).status_code == 409, "needs a bed or a crop"
    schedule = feed(client, bed_id=bed["id"], crop_id="tomato").json()
    assert [f["id"] for f in client.get("/api/dashboard").json()["feeds_due"]] == [schedule["id"]]

    sent = client.post("/api/notifications/due").json()
    assert sent["sent_to"] == "notify.mobile_app_demo_phone"
    assert "Liquid seaweed for Tomato in North bed, 10 mL per 9 L (3 days overdue)" in ha.sent_notifications[0]["message"]

    applied = client.post(f"/api/feeds/{schedule['id']}/apply").json()
    assert applied["feed"]["next_due"] == (TODAY + timedelta(days=14)).isoformat()
    assert applied["feed"]["last_applied"] and applied["previous_due"] == schedule["next_due"]
    assert client.get("/api/dashboard").json()["feeds_due"] == []
    assert client.post("/api/notifications/due").json()["sent_to"] is None

    # Undo, the way the page does it.
    client.delete(f"/api/activity/{applied['activity_id']}")
    undone = client.patch(f"/api/feeds/{schedule['id']}", json={"next_due": applied["previous_due"]}).json()
    assert undone["last_applied"] is None and undone["next_due"] == schedule["next_due"]


def test_notifications_need_a_service(make_client, ha):
    options = {"climate_zone": "au_wa_perth", "notification_service": "", "default_unit": "metric"}
    with make_client(options=options) as client:
        assert client.post("/api/notifications/test").status_code == 409
    with make_client(options=options | {"notification_service": "notify.nobody"}) as client:
        assert "notify.nobody" in client.post("/api/notifications/test").json()["detail"]


# ---------------------------------------------------------------- dashboard and activity


def test_dashboard_harvest_groups(client, bed):
    plant(client, bed, "radish", spots=((10, 10), (20, 10)), method="seed",
          planted_on=(TODAY - timedelta(days=25)).isoformat())
    plant(client, bed, "garlic", spots=((50, 50),), method="seed")
    group, = client.get("/api/dashboard").json()["harvest"]
    assert group["crop_name"] == "Radish" and group["count"] == 2 and group["days"] == 5
    for crop in client.get("/api/dashboard").json()["plant_now"]:
        assert crop["sow"] or crop["transplant"]


def test_activity_filters_and_paging(client, bed):
    other = client.post("/api/beds", json={"name": "South bed", "width_cm": 100, "length_cm": 120}).json()
    for n in range(5):
        client.post("/api/activity", json={"type": "watering", "bed_id": bed["id"], "litres": n + 1})
    client.post("/api/activity", json={"type": "note", "bed_id": other["id"], "notes": "<b>aphids</b>"})
    assert len(client.get(f"/api/activity?bed_id={bed['id']}").json()["items"]) == 5
    assert len(client.get("/api/activity?type=note&type=harvest").json()["items"]) == 1
    seen, cursor = [], ""
    while cursor is not None:
        page = client.get("/api/activity?limit=2" + (f"&before={cursor}" if cursor else "")).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next"]
    assert len(seen) == len(set(seen)) == 6
    assert client.get("/api/activity?before=1;DROP").status_code == 422
    assert client.post("/api/activity", json={"type": "watering"}).status_code == 422
    assert client.post("/api/activity", json={"type": "note", "notes": "x", "occurred_at": "2999-01-01T00:00"}).status_code == 409


# ---------------------------------------------------------------- storage


def test_failed_migration_leaves_the_database_alone(tmp_path, monkeypatch):
    path = tmp_path / "garden.db"
    Database(path).initialise()
    monkeypatch.setattr(database, "MIGRATIONS", (*database.MIGRATIONS, "CREATE TABLE extra (id); SELECT nope;"))
    with pytest.raises(sqlite3.Error):
        Database(path).initialise()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extra'").fetchone()
    conn.close()
    monkeypatch.undo()
    monkeypatch.setattr(database, "MIGRATIONS", ())
    with pytest.raises(RuntimeError, match="newer version"):
        Database(path).initialise()
