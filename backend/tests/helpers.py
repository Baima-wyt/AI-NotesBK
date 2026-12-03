"""测试辅助函数。"""
from __future__ import annotations


def register(client, username="tester", password="secret66", invite=""):
    resp = client.post(
        "/api/auth/register",
        json={"username": username, "password": password, "invite_code": invite},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data, {"Authorization": f"Bearer {data['token']}"}
