#!/usr/bin/env python3
"""读取腾讯文档更新表，校验后发布 update.json 到 Gitee。"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SHEET_URL = "https://docs.qq.com/sheet/DVlhxbXRUdmtWdmll"
GITEE_API = "https://gitee.com/api/v5"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126"
CELL_RE = re.compile(r'"q",\["((?:[^"\\]|\\.)*)",([\d.]+),([\d.]+)\]')
VERSION_RE = re.compile(r"[Vv]?\s*(\d+(?:\.\d+)*)")
HTTP_URL_RE = re.compile(r"^(?:https?://|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}/)\S+$", re.IGNORECASE)


class SyncError(RuntimeError):
    pass


def unescape_cell(value):
    return (
        value.replace(r'\"', '"')
        .replace(r"\\", "\\")
        .replace(r"\n", "\n")
        .replace(r"\r", "")
        .replace(r"\t", " ")
    )


def decode_sheet(raw):
    try:
        return urllib.parse.unquote_to_bytes(raw).decode("utf-8", "replace")
    except Exception as exc:
        raise SyncError(f"表格内容解码失败: {exc}") from exc


def parse_sheet(raw):
    if len(raw) < 100_000:
        raise SyncError(f"表格返回内容异常（{len(raw)} 字节）")
    decoded = decode_sheet(raw)
    matches = CELL_RE.findall(decoded)
    if not matches:
        raise SyncError("表格内容格式无法识别")

    cells = [(unescape_cell(text), float(x), float(y)) for text, x, y in matches]
    cells.sort(key=lambda c: (c[2], c[1]))
    rows = []
    for cell in cells:
        for row in rows:
            if abs(row[0][2] - cell[2]) <= 6:
                row.append(cell)
                break
        else:
            rows.append([cell])
    for row in rows:
        row.sort(key=lambda c: c[1])

    def find_row(label):
        for row in rows:
            if any(text.strip() == label and x < 120 for text, x, _ in row):
                return row
        return None

    def pick_text(row, min_x, max_x):
        if row is None:
            return ""
        return " ".join(
            text.strip() for text, x, _ in row
            if min_x <= x <= max_x and text.strip()
        )

    result = {
        "biliName": "",
        "biliURL": "",
        "diskName": "",
        "diskURL": "",
        "version": "",
        "items": [],
    }

    row = find_row("账号主页")
    if row:
        result["biliName"] = pick_text(row, 130, 360)
        result["biliURL"] = pick_text(row, 360, 600)

    row = find_row("更新网盘链接")
    if row:
        result["diskName"] = pick_text(row, 130, 360)
        result["diskURL"] = pick_text(row, 360, 600)

    row = find_row("版本号")
    if row:
        raw_version = pick_text(row, 130, 900)
        match = VERSION_RE.search(raw_version.strip())
        if match:
            result["version"] = match.group(1)

    row = find_row("更新内容")
    if row:
        label_y = next(y for text, _, y in row if text.strip() == "更新内容")
        candidates = [
            (text, x, y) for text, x, y in cells
            if text.strip() and text.strip() != "更新内容"
            and 120 <= x <= 900 and 100 < y < label_y + 400
        ]
        candidates.sort(key=lambda c: (abs(c[2] - label_y), c[2]))
        picked = []
        last_distance = -1.0
        for cell in candidates:
            distance = abs(cell[2] - label_y)
            if last_distance < 0:
                if distance > 30:
                    break
            elif distance - last_distance > 30:
                break
            picked.append(cell)
            last_distance = distance
        picked.sort(key=lambda c: c[2])
        for text, _, _ in picked:
            result["items"].extend(
                line.strip() for line in text.splitlines() if line.strip()
            )

    if not any((result["biliName"], result["diskName"], result["version"])):
        raise SyncError("表格单元格解析为空（布局可能已调整）")
    return result


def validate_manifest(data):
    errors = []
    if not VERSION_RE.fullmatch(data.get("version", "")):
        errors.append("版本号必须为数字点分格式，例如 3.1 或 3.1.2")
    for key in ("diskName", "diskURL", "biliName", "biliURL"):
        if not str(data.get(key, "")).strip():
            errors.append(f"{key} 不能为空")
    for key in ("diskURL", "biliURL"):
        value = str(data.get(key, "")).strip()
        if value and not HTTP_URL_RE.fullmatch(value):
            errors.append(f"{key} 不是有效的 http(s) 链接")
    items = data.get("items")
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        errors.append("items 必须是字符串数组")
    if errors:
        raise SyncError("更新清单校验失败: " + "；".join(errors))
    return data


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def request(url, *, token=None, method="GET", payload=None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"token {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise SyncError(f"HTTP {exc.code}: {body[:500]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SyncError(f"网络请求失败: {exc}") from exc


def fetch_sheet(url=SHEET_URL):
    last_error = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://docs.qq.com/",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                raw = response.read()
            return parse_sheet(raw)
        except (urllib.error.URLError, TimeoutError, SyncError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise SyncError(f"读取腾讯文档失败: {last_error}")


def build_manifest(data):
    return validate_manifest({
        "version": data["version"].strip(),
        "items": [item.strip() for item in data.get("items", []) if item.strip()],
        "diskName": data["diskName"].strip(),
        "diskURL": data["diskURL"].strip(),
        "biliName": data["biliName"].strip(),
        "biliURL": data["biliURL"].strip(),
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })


def publish(manifest, *, owner, repo, token, filename="update.json"):
    if not token:
        raise SyncError("缺少 GITEE_TOKEN")
    file_url = f"{GITEE_API}/repos/{owner}/{repo}/contents/{filename}"
    try:
        _, existing = request(file_url, token=token)
    except SyncError as exc:
        if "HTTP 404" not in str(exc):
            raise
        existing = None

    if existing:
        try:
            old_data = json.loads(base64.b64decode(existing["content"]))
            old_version = old_data["version"]
        except (KeyError, ValueError, TypeError) as exc:
            raise SyncError("Gitee 上已有 update.json，但内容无法解析；为避免误覆盖，已停止") from exc
        if version_key(manifest["version"]) < version_key(old_version):
            raise SyncError(f"拒绝版本回退: {manifest['version']} < {old_version}")
        comparable = lambda item: {k: v for k, v in item.items() if k != "updatedAt"}
        if comparable(manifest) == comparable(old_data):
            print(f"无需更新，当前版本 {manifest['version']}")
            return False

    payload = {
        "access_token": token,
        "content": base64.b64encode(
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii") + "\n",
        "message": f"更新版本清单到 {manifest['version']}",
        "branch": existing.get("ref") if existing else "master",
    }
    if existing:
        payload["sha"] = existing["sha"]
    request(file_url, token=token, method="PUT" if existing else "POST", payload=payload)
    print(f"发布成功: {manifest['version']}")
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只读取并打印，不写入 Gitee")
    args = parser.parse_args()
    data = fetch_sheet()
    manifest = build_manifest(data)
    if args.dry_run:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return
    publish(
        manifest,
        owner=os.environ.get("GITEE_OWNER", "yimo2526"),
        repo=os.environ.get("GITEE_REPO", "w-b-account-manager--update"),
        token=os.environ.get("GITEE_TOKEN", ""),
    )


if __name__ == "__main__":
    try:
        main()
    except SyncError as exc:
        print(f"同步失败: {exc}", file=sys.stderr)
        sys.exit(1)
