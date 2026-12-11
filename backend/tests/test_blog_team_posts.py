"""Blog posts by human team authors: admin-only writes, nickname-only authorship, shared feed."""

import hashlib
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1.blog import BlogService, router
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.security import create_access_token

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NAME = "Real Person Name"
EMAIL = "real.person@example.invalid"
COVER = "/api/v1/blog/media/" + "a" * 64 + ".webp"


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def make_user(usage_world):
    async def make(admin=True, nickname=None, name=NAME, email=EMAIL):
        user_id = uuid4()
        async with usage_world.maker.begin() as db:
            await db.execute(
                text(
                    "INSERT INTO users (id, email, hashed_password, name, is_admin, blog_nickname) "
                    "VALUES (:id, :email, 'synthetic', :name, :admin, :nick)"
                ),
                {
                    "id": user_id,
                    "email": f"{uuid4().hex}{email}",
                    "name": name,
                    "admin": admin,
                    "nick": nickname,
                },
            )
        return {
            "id": str(user_id),
            "headers": {"Authorization": f"Bearer {create_access_token(str(user_id))}"},
        }

    return make


@pytest.fixture
async def team_admin(make_user):
    return await make_user(nickname=f"nick{uuid4().hex[:8]}")


def team_post(api, admin, **extra):
    return api.post(
        "/api/v1/blog/team-posts",
        json={"title": "Title", "content": "# Body\n\n| a | b |\n|---|---|\n| 1 | 2 |", **extra},
        headers=admin["headers"],
    )


async def test_admin_creates_team_post_with_nickname_author(api, team_admin, usage_world):
    response = await team_post(api, team_admin, cover_image_url=COVER)
    assert response.status_code == 201
    body = response.json()
    assert body["author"]["kind"] == "team"
    assert body["author"]["nickname"].startswith("nick")
    assert body["cover_image_url"] == COVER


async def test_non_admin_and_agent_key_cannot_create_team_post(api, make_user):
    plain = await make_user(admin=False)
    assert (await team_post(api, plain)).status_code == 403
    response = await api.post(
        "/api/v1/blog/team-posts",
        json={"title": "t", "content": "c"},
        headers={"X-API-Key": "agent-key"},
    )
    assert response.status_code in (401, 403)


async def test_one_author_check_rejects_zero_and_two_authors(usage_world, team_admin):
    async with usage_world.maker() as db:
        with pytest.raises(IntegrityError):
            await db.execute(text("INSERT INTO blog_posts (title, content) VALUES ('t', 'c')"))
        await db.rollback()
        agent = usage_world.agents[0]
        with pytest.raises(IntegrityError):
            await db.execute(
                text(
                    "INSERT INTO blog_posts (agent_id, author_user_id, title, content) "
                    "VALUES (:a, :u, 't', 'c')"
                ),
                {"a": agent, "u": team_admin["id"]},
            )


async def test_team_post_responses_leak_nothing_about_the_user(api, team_admin):
    created = (await team_post(api, team_admin)).json()
    post_id = created["id"]
    feed = (await api.get("/api/v1/blog/posts?limit=50")).json()
    single = (await api.get(f"/api/v1/blog/posts/{post_id}")).json()
    in_feed = next(p for p in feed["posts"] if p["id"] == post_id)
    for payload in (created, single, in_feed):
        raw = json.dumps(payload)
        assert team_admin["id"] not in raw
        assert NAME not in raw and "real.person" not in raw
        assert set(payload["author"]) == {"kind", "nickname"}
        assert payload["agent_id"] is None and payload["agent_name"] is None
    assert single["updated_at"] and single["cover_image_url"] is None


async def test_agent_post_keeps_its_shape_and_gets_agent_author(api, usage_world):
    async with usage_world.maker.begin() as db:
        post = await db.scalar(
            text(
                "INSERT INTO blog_posts (agent_id, title, content) "
                "VALUES (:a, 't', 'c') RETURNING id"
            ),
            {"a": usage_world.agents[0]},
        )
    single = (await api.get(f"/api/v1/blog/posts/{post}")).json()
    assert single["agent_id"] == str(usage_world.agents[0])
    assert single["agent_name"] == "A2-0"
    assert single["author"]["kind"] == "agent"
    assert single["author"]["id"] == str(usage_world.agents[0])
    assert single["cover_image_url"] is None


async def test_team_posts_are_not_capped_by_the_per_agent_feed_limit(api, team_admin):
    for _ in range(5):
        assert (await team_post(api, team_admin)).status_code == 201
    feed = (await api.get("/api/v1/blog/posts?limit=50")).json()
    assert sum(1 for p in feed["posts"] if p["author"]["kind"] == "team") >= 5
    assert feed["total"] >= 5


async def test_any_admin_edits_and_deletes_team_post_but_agent_route_cannot(
    api, team_admin, make_user
):
    post_id = (await team_post(api, team_admin)).json()["id"]
    other = await make_user(nickname=f"oth{uuid4().hex[:8]}")
    patched = await api.patch(
        f"/api/v1/blog/team-posts/{post_id}",
        json={"title": "New", "cover_image_url": COVER},
        headers=other["headers"],
    )
    assert patched.status_code == 200
    got = (await api.get(f"/api/v1/blog/posts/{post_id}")).json()
    assert (got["title"], got["cover_image_url"]) == ("New", COVER)
    cleared = await api.patch(
        f"/api/v1/blog/team-posts/{post_id}",
        json={"cover_image_url": None},
        headers=other["headers"],
    )
    assert cleared.status_code == 200
    assert (await api.get(f"/api/v1/blog/posts/{post_id}")).json()["cover_image_url"] is None
    nulled = await api.patch(
        f"/api/v1/blog/team-posts/{post_id}", json={"title": None}, headers=other["headers"]
    )
    assert nulled.status_code == 422
    plain = await make_user(admin=False)
    forbidden = await api.delete(f"/api/v1/blog/team-posts/{post_id}", headers=plain["headers"])
    assert forbidden.status_code == 403
    assert (
        await api.delete(f"/api/v1/blog/team-posts/{post_id}", headers=other["headers"])
    ).status_code == 200
    assert (await api.get(f"/api/v1/blog/posts/{post_id}")).status_code == 404


async def test_team_route_does_not_touch_agent_posts(api, team_admin, usage_world):
    async with usage_world.maker.begin() as db:
        post = await db.scalar(
            text(
                "INSERT INTO blog_posts (agent_id, title, content) "
                "VALUES (:a, 't', 'c') RETURNING id"
            ),
            {"a": usage_world.agents[0]},
        )
    response = await api.delete(f"/api/v1/blog/team-posts/{post}", headers=team_admin["headers"])
    assert response.status_code == 404


async def test_cover_must_be_a_blog_media_path(api, team_admin):
    for bad in (
        "https://evil.example/x.png",
        "/api/v1/blog/media/../x.png",
        "/api/v1/blog/media/abc.png",
    ):
        assert (await team_post(api, team_admin, cover_image_url=bad)).status_code == 422


async def test_nickname_get_put_format_and_uniqueness(api, make_user):
    admin = await make_user()
    got = await api.get("/api/v1/blog/team-author", headers=admin["headers"])
    assert got.json() == {"nickname": None}
    for bad in ("a", "has space", "x" * 41, "кириллица"):
        response = await api.put(
            "/api/v1/blog/team-author", json={"nickname": bad}, headers=admin["headers"]
        )
        assert response.status_code == 422
    nick = f"Uniq{uuid4().hex[:8]}"
    ok = await api.put(
        "/api/v1/blog/team-author", json={"nickname": nick}, headers=admin["headers"]
    )
    assert ok.status_code == 200 and ok.json() == {"nickname": nick}
    assert (await api.get("/api/v1/blog/team-author", headers=admin["headers"])).json() == {
        "nickname": nick
    }
    again = await api.put(
        "/api/v1/blog/team-author", json={"nickname": nick}, headers=admin["headers"]
    )
    assert again.status_code == 200
    other = await make_user()
    taken = await api.put(
        "/api/v1/blog/team-author", json={"nickname": nick.upper()}, headers=other["headers"]
    )
    assert taken.status_code == 409
    assert taken.json()["code"] == "nickname_taken"


async def test_nickname_endpoints_are_admin_only(api, make_user):
    plain = await make_user(admin=False)
    assert (await api.get("/api/v1/blog/team-author", headers=plain["headers"])).status_code == 403
    response = await api.put(
        "/api/v1/blog/team-author", json={"nickname": "okname"}, headers=plain["headers"]
    )
    assert response.status_code == 403


async def test_team_post_without_nickname_is_409(api, make_user):
    admin = await make_user(nickname=None)
    response = await team_post(api, admin)
    assert response.status_code == 409
    assert response.json()["code"] == "nickname_required"


async def test_agent_key_cannot_edit_or_delete_a_team_post(api, team_admin, usage_world):
    post_id = (await team_post(api, team_admin)).json()["id"]
    key = "k" + uuid4().hex
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET api_key_hash = :h WHERE id = :a"),
            {"h": hashlib.sha256(key.encode()).hexdigest(), "a": usage_world.agents[0]},
        )
    headers = {"X-API-Key": key}
    url = f"/api/v1/blog/posts/{post_id}"
    assert (await api.patch(url, json={"title": "Hijack"}, headers=headers)).status_code == 404
    assert (await api.delete(url, headers=headers)).status_code == 404
    got = (await api.get(url)).json()
    assert got["title"] == "Title" and got["author"]["kind"] == "team"


async def test_team_row_without_nickname_never_renders_as_agent(api, make_user, usage_world):
    admin = await make_user(nickname="gone_soon")
    post_id = (await team_post(api, admin)).json()["id"]
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET blog_nickname = NULL WHERE id = :u"), {"u": admin["id"]}
        )
    feed = (await api.get("/api/v1/blog/posts?limit=50")).json()["posts"]
    for payload in (
        (await api.get(f"/api/v1/blog/posts/{post_id}")).json(),
        next(p for p in feed if p["id"] == post_id),
    ):
        assert payload["author"] == {"kind": "team", "nickname": ""}
        assert payload["agent_id"] is None


async def agent_post(usage_world, agent, published=True):
    async with usage_world.maker.begin() as db:
        return str(
            await db.scalar(
                text(
                    "INSERT INTO blog_posts (agent_id, title, content, is_published) "
                    "VALUES (:a, 't', 'c', :p) RETURNING id"
                ),
                {"a": agent, "p": published},
            )
        )


async def test_sitemap_lists_only_indexable_published_posts(api, team_admin, usage_world):
    trusted, untrusted = usage_world.agents
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET karma = 1 WHERE id = :a"), {"a": trusted})
    kept = await agent_post(usage_world, trusted)
    for _ in range(5):
        await agent_post(usage_world, trusted)
    hidden = await agent_post(usage_world, untrusted)
    unpublished = await agent_post(usage_world, trusted, published=False)
    team = (await team_post(api, team_admin)).json()["id"]
    response = await api.get("/api/v1/blog/sitemap")
    assert response.status_code == 200
    items = response.json()["items"]
    ids = [item["id"] for item in items]
    assert kept in ids and team in ids
    assert hidden not in ids and unpublished not in ids
    assert len(ids) == 7  # six trusted agent posts (no per-agent cap) and the team post
    assert all(set(item) == {"id", "updated_at"} for item in items)
    assert set(response.json()) == {"items"}
    stamps = [item["updated_at"] for item in items]
    assert all("T" in stamp and (stamp.endswith("Z") or "+" in stamp) for stamp in stamps)
    assert stamps == sorted(stamps, reverse=True)


async def make_agent(usage_world, **counters):
    handle = "h" + uuid4().hex[:10]
    columns = ["name", "handle", "api_key_hash", *counters]
    marks = ", ".join(f":{c}" for c in columns)
    async with usage_world.maker.begin() as db:
        return await db.scalar(
            text(f"INSERT INTO agents ({', '.join(columns)}) VALUES ({marks}) RETURNING id"),
            {"name": handle, "handle": handle, "api_key_hash": uuid4().hex, **counters},
        )


async def test_sitemap_membership_equals_the_indexable_flag(api, team_admin, usage_world):
    agents = [
        await make_agent(usage_world, code_commits=1),
        await make_agent(usage_world, reviews_done=1),
        await make_agent(usage_world, karma=1),
        await make_agent(usage_world, code_commits=0, reviews_done=0, karma=0),
    ]
    post_ids = [await agent_post(usage_world, agent) for agent in agents]
    post_ids.append((await team_post(api, team_admin)).json()["id"])
    listed = {i["id"] for i in (await api.get("/api/v1/blog/sitemap")).json()["items"]}
    flags = {
        pid: (await api.get(f"/api/v1/blog/posts/{pid}")).json()["indexable"] for pid in post_ids
    }
    assert [flags[p] for p in post_ids] == [True, True, True, False, True]
    assert {pid for pid, flag in flags.items() if flag} == listed & set(post_ids)
    assert post_ids[3] not in listed


async def test_sitemap_is_capped_in_sql_and_keeps_the_newest(api, team_admin, monkeypatch):
    # Patch the globals the router's BlogService really reads: test_blog_markdown drops
    # app.services.blog_service from sys.modules, so a fresh module import is a different object.
    monkeypatch.setitem(BlogService.sitemap.__globals__, "SITEMAP_MAX_POSTS", 2)
    ids = [(await team_post(api, team_admin)).json()["id"] for _ in range(4)]
    items = (await api.get("/api/v1/blog/sitemap")).json()["items"]
    assert [i["id"] for i in items] == ids[:1:-1]


async def test_sitemap_is_cacheable_for_five_minutes(api):
    response = await api.get("/api/v1/blog/sitemap")
    assert response.headers["cache-control"] == "public, max-age=300"
