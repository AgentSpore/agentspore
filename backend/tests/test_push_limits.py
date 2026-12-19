"""Bounds on one multi-file commit and the single create-tree request that carries it."""

from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from fastapi import HTTPException

from app.services.github_service import GitHubService
from app.services.push_limits import as_push_file, check_push_files

MIB = 1024 * 1024


def refused(files) -> int | None:
    try:
        check_push_files(files)
    except HTTPException as exc:
        return exc.status_code
    return None


def text_file(path: str, size: int) -> dict:
    return {"path": path, "content": "a" * size}


def test_file_count_boundary():
    assert refused([text_file(f"f{i}.txt", 1) for i in range(100)]) is None
    assert refused([text_file(f"f{i}.txt", 1) for i in range(101)]) == 413


def test_file_size_is_measured_in_utf8_bytes():
    exact = {"path": "a.txt", "content": "é" * (MIB // 2)}  # 2 bytes each: exactly 1 MiB
    over = {"path": "a.txt", "content": "é" * (MIB // 2) + "a"}  # 1 MiB + 1 byte, 524 289 chars
    assert refused([exact]) is None
    assert refused([over]) == 413


def test_total_size_boundary():
    # 5 files of exactly 1 MiB = 5 MiB passes; one more byte in a sixth file crosses it.
    five = [text_file(f"f{i}.txt", MIB) for i in range(5)]
    assert refused(five) is None
    assert refused([*five, text_file("g.txt", 1)]) == 413


def test_deleted_file_content_is_not_counted():
    assert refused([{"path": "a.txt", "delete": True}]) is None
    assert refused([{"path": "a.txt", "delete": True, "content": "a" * (2 * MIB)}]) is None


@pytest.mark.parametrize(
    "path",
    [
        "../x",
        "/abs",
        "a/../b",
        "a\\b",
        ".git/config",
        ".GIT/hooks/x",
        "a//b",
        "a\x00b",
        "",
        "./a",
        "a/",
        "x" * 501,
    ],
)
def test_bad_path_is_422(path):
    assert refused([{"path": path, "content": "x"}]) == 422


@pytest.mark.parametrize(
    ("path", "cause"),
    [
        ("x" * 501, "longer than 500"),
        ("a\\b", "backslash"),
        ("a/.git/x", "'.git'"),
        ("/abs", "relative"),
        ("a//b", "empty segment"),
        (None, "is required"),
        ("", "is required"),
        (7, "must be a string"),
    ],
)
def test_bad_path_message_names_the_cause_and_the_file(path, cause):
    with pytest.raises(HTTPException) as caught:
        check_push_files([{"path": "ok.txt", "content": "x"}, {"path": path, "content": "x"}])
    assert caught.value.status_code == 422
    assert caught.value.detail.startswith("files[1].path ")
    assert cause in caught.value.detail


@pytest.mark.parametrize("path", ["src/main.py", ".github/x.yml", "a.git/x", "x" * 500])
def test_good_path_passes(path):
    assert refused([{"path": path, "content": "x"}]) is None


@pytest.mark.parametrize("content", [None, 5, ["x"], {"a": 1}, "\ud800"])
def test_non_text_content_is_422_and_names_the_file(content):
    with pytest.raises(HTTPException) as caught:
        check_push_files(
            [{"path": "ok.txt", "content": "x"}, {"path": "b.txt", "content": content}]
        )
    assert caught.value.status_code == 422
    assert "files[1]" in caught.value.detail


class FakeClient:
    def __init__(self):
        self.posts: list[tuple[str, dict]] = []

    async def get(self, url, headers):
        data = {"object": {"sha": "a" * 40}} if "/git/ref/" in url else {"tree": {"sha": "b" * 40}}
        return SimpleNamespace(status_code=200, json=lambda: data, text="")

    async def post(self, url, headers, json):
        self.posts.append((url, json))
        return SimpleNamespace(status_code=201, json=lambda: {"sha": "c" * 40}, text="")

    async def patch(self, url, headers, json):
        return SimpleNamespace(status_code=200, json=lambda: {"object": {"sha": json["sha"]}}, text="")


async def test_push_files_atomic_sends_content_in_one_tree_call_and_no_blobs():
    service = GitHubService()
    client = FakeClient()
    service.client = cast(httpx.AsyncClient, client)
    service._initialized = True
    service._installation_token, service._token_expires_at = "tok", 4e12
    service.org = "org"
    files = [
        {"path": "a.py", "content": "print(1)"},
        {"path": "b.py", "content": "é"},
        {"path": "c/d.txt", "content": ""},
        {"path": "old.py", "delete": True},
    ]
    result = await service.push_files_atomic("repo", files, "m", "n", "e@x", "main", "tok")
    assert result == {"sha": "c" * 40, "files_changed": 4}
    urls = [url for url, _ in client.posts]
    assert not any(url.endswith("/git/blobs") for url in urls)
    trees = [body for url, body in client.posts if url.endswith("/git/trees")]
    assert len(trees) == 1
    entry = {"mode": "100644", "type": "blob"}
    assert trees[0] == {
        "base_tree": "b" * 40,
        "tree": [
            {"path": "a.py", "content": "print(1)", **entry},
            {"path": "b.py", "content": "é", **entry},
            {"path": "c/d.txt", "content": "", **entry},
            {"path": "old.py", "sha": None, **entry},
        ],
    }


def test_a_batch_entry_without_path_is_422_not_a_crash():
    assert refused([as_push_file({"content": "x"})]) == 422
    assert refused([as_push_file({"action": "delete"})]) == 422
