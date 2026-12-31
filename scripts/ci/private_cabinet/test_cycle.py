"""Private workspace with four real web sessions and an upgraded database."""

import os
import socket
from contextlib import ExitStack
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from stand import API, LEGACY, ORIGIN, USERS, run, start

OWNER, READER, OTHER, ADMIN = USERS
BASE = API + "/api/v1/private-projects"


def check_width(page, name):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if folder := os.getenv("CABINET_SCREENSHOTS"):
        page.screenshot(
            path=Path(folder) / (name + ".png"), animations="disabled", full_page=True
        )


def api(page, path="", code=200, body=None, method="GET"):
    status, data, cache = page.evaluate(
        """async ([url,method,body])=>{
        const r=await fetch(url,{method,headers:{Authorization:'Bearer '+localStorage.getItem('access_token'),
            'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
        return [r.status,r.status===200||r.status===201?await r.json():null,r.headers.get('cache-control')]
    }""",
        [BASE + path, method, body],
    )
    assert status == code, (method, code, status)
    assert "no-store" in cache
    return data


def session(browser, index, password):
    ctx = browser.new_context(
        viewport={"width": 390 if index == 1 else 1280, "height": 910},
        service_workers="block",
    )
    ctx.route(
        "**/*",
        lambda route: (
            route.continue_()
            if route.request.url.startswith((ORIGIN + "/", API + "/"))
            else route.abort()
        ),
    )
    ctx.add_cookies([{"name": "agentspore_locale", "value": "en", "url": ORIGIN}])
    page = ctx.new_page()
    page.set_default_timeout(10000)
    page.goto(ORIGIN + "/login?next=/profile/private")
    page.locator("#auth-email").fill(f"user{index}@example.org")
    page.locator("#auth-password").fill(password)
    with page.expect_response(API + "/api/v1/auth/login") as result:
        page.locator("button[type=submit]").click()
    assert result.value.status == 200
    expect(page.get_by_text(USERS[index], exact=True)).to_be_visible(timeout=10000)
    return page


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def confirm(page, name):
    button(page, name).click()
    dialog = page.get_by_role("dialog")
    expect(button(dialog, "Cancel")).to_be_focused()
    button(dialog, name).click()
    expect(dialog).to_have_count(0)


def invite(owner, reader, path):
    owner.locator("#reader").fill(READER)
    confirm(owner, "Invite reader")
    expect(button(owner, "Cancel invitation")).to_be_visible()
    inbox = api(reader, "/inbox")
    assert len(inbox) == 1 and set(inbox[0]) == {"owner_id", "id", "expires_at"}
    key = inbox[0]["id"]
    assert inbox[0]["owner_id"] == OWNER
    assert (
        api(owner, path + "/invitations", 200, {"user_id": READER}, "POST")["id"] == key
    )
    expect(owner.get_by_text(key[:8].upper(), exact=False)).to_be_visible()
    return "/invitations/" + key


def respond(reader, invitation, decision):
    reader.reload()
    button(reader, "Invitations").click()
    expect(
        reader.get_by_text(invitation.split("/")[-1][:8].upper(), exact=False)
    ).to_be_visible()
    expect(reader.get_by_text("Atlas Studio")).to_have_count(0)
    confirm(reader, decision)


def actions(owner, path):
    return [event["action"] for event in reversed(api(owner, path + "/audit"))]


def register(owner, admin):
    project = dict(owner_id=OWNER, title="Atlas Studio", repo_name="atlas-studio")
    api(owner, "", 403, project, "POST")
    return "/" + api(admin, "", 201, project, "POST")["id"]


def check_hidden(page, path):
    for suffix in ("", "/access", "/audit", "/invitations"):
        api(page, path + suffix, 404)
    assert not api(page, "/search", 200, {"query": "Atlas"}, "POST")


def open_project(owner, path):
    owner.reload()
    owner.get_by_role("searchbox").fill("atlas-studio")
    with owner.expect_response(
        lambda resp: "/private-projects/search?" in resp.url
    ) as result:
        button(owner, "Search").click()
    assert result.value.status == 200 and "atlas" not in result.value.url
    expect(owner.get_by_text("Legacy Pilot")).to_have_count(0)
    owner.get_by_text("Atlas Studio").click()
    expect(owner.locator("#reader")).to_be_visible()
    assert actions(owner, path) == ["opened"]


def reject_invitations(owner, reader, outsider, path):
    cancelled = invite(owner, reader, path)
    api(outsider, cancelled + "/accept", 404, method="POST")
    api(reader, path, 404)
    confirm(owner, "Cancel invitation")
    api(reader, cancelled + "/accept", 404, method="POST")
    declined = invite(owner, reader, path)
    respond(reader, declined, "Decline")
    api(reader, declined + "/accept", 404, method="POST")
    button(owner, "Access log").click()
    expect(owner.get_by_text("Reader declined")).to_be_visible()
    button(owner, "Access").click()


def accept(owner, reader, path):
    invitation = invite(owner, reader, path)
    respond(reader, invitation, "Accept")
    api(reader, invitation + "/accept", 204, method="POST")
    assert not api(reader, "/inbox")
    assert (
        api(reader, "/search", 200, {"query": "Atlas"}, "POST")[0]["role"] == "reader"
    )
    button(reader, "Projects").click()
    reader.get_by_text("Atlas Studio").click()
    expect(reader.get_by_text("You can view this card.", exact=False)).to_be_visible()
    expect(button(reader, "Access log")).to_have_count(0)
    check_width(reader, "reader")
    api(reader, path + "/invitations", 404)
    api(reader, path + "/audit", 404)
    api(reader, path + "/invitations", 404, {"user_id": OTHER}, "POST")
    api(reader, path + invitation, 404, method="DELETE")
    return invitation


def revoke(owner, reader, path, invitation):
    expected = [
        "opened",
        "invited",
        "cancelled",
        "invited",
        "declined",
        "invited",
        "accepted",
        "opened",
    ]
    assert actions(owner, path) == expected
    with reader.expect_response(BASE + path + "/access", timeout=25000) as result:
        expect(button(owner, "Revoke access")).to_be_visible(timeout=22000)
    assert result.value.status == 204 and actions(owner, path) == expected
    with reader.expect_response(BASE + path + "/access", timeout=25000) as after:
        confirm(owner, "Revoke access")
        api(reader, path, 404)
        api(reader, invitation + "/accept", 404, method="POST")
        button(owner, "Access log").click()
        expect(owner.get_by_text("Owner revoked access")).to_have_count(1)
        expect(owner.get_by_text("Owner cancelled an invitation")).to_have_count(1)
        check_width(owner, "audit")
    assert after.value.status == 404
    check_hidden(reader, path)
    alert = reader.get_by_role("main").get_by_role("alert")
    expect(alert).to_contain_text("Access could not be verified")
    expect(reader.get_by_text("Atlas Studio")).to_have_count(0)
    with reader.expect_response(BASE + path) as retry:
        button(reader, "Try again").click()
    assert retry.value.status == 404
    expect(alert).to_contain_text("Access could not be verified")
    assert actions(owner, path) == expected + ["access_revoked"]


class PrivateCabinet(TestCase):
    def test_occupied_port_rejected_before_launch(self):
        with ExitStack() as stack, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with patch("stand.subprocess.Popen") as launch:
                with self.assertRaises(OSError):
                    run(stack, ["unused"], {}, ".", listener.getsockname()[1])
                launch.assert_not_called()

    def test_owner_reader_and_outsider(self):
        with ExitStack() as stack:
            sql, password = start(stack)
            pw = stack.enter_context(sync_playwright())
            browser = pw.chromium.launch()
            stack.callback(browser.close)
            owner, reader, outsider, admin = [
                session(browser, i, password) for i in range(4)
            ]
            assert api(reader)[0]["role"] == "reader"
            assert api(outsider) == [] and api(outsider, "/inbox") == []
            assert api(owner, "/" + LEGACY + "/audit")[0]["action"] == "revoked"
            path = register(owner, admin)
            for page in (reader, outsider, admin):
                check_hidden(page, path)
            assert not actions(owner, path)
            open_project(owner, path)
            reject_invitations(owner, reader, outsider, path)
            invitation = accept(owner, reader, path)
            revoke(owner, reader, path, invitation)
            assert (
                sql(
                    f"SELECT count(*) FROM private_project_audit WHERE project_id='{path[1:]}'"
                )
                == "9"
            )
