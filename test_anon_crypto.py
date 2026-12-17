"""
test_anon_crypto.py  E1 匿名反映加密的自我測試 (也是 demo：每一項對應一個密碼學性質)

執行：python test_anon_crypto.py
用暫存資料夾和暫時的金鑰，不會動到 data/ 和你的金鑰。全部通過最後印「全部通過」。
中間印出幾行「解不開」是正常的：那是在故意測試被竄改的資料和錯誤的金鑰。
ANON_CRYPTO_BACKEND=openssl python test_anon_crypto.py   指定只用 Python 內建的 OpenSSL 測試
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="anon_crypto_test_"))
os.environ["DATA_DIR"] = str(TMP / "data")                      # 必須在 import database 之前設定
os.environ["COMPLAINT_KEY_FILE"] = str(TMP / "keys" / "complaint.key")
os.environ.pop("COMPLAINT_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import anon_crypto  # noqa: E402

passed = 0


def check(title: str, ok: bool, detail: str = ""):
    global passed
    print(("  ✅ " if ok else "  ❌ ") + title + (f"\n       {detail}" if detail else ""))
    if not ok:
        raise SystemExit(f"\n測試失敗：{title}")
    passed += 1


def tamper(sealed: str) -> str:
    """把密文的第一個 byte 翻轉一個位元 (模擬有人改了資料檔)"""
    version, nonce, ct = sealed.split(":")
    raw = bytearray(anon_crypto._b64d(ct))
    raw[0] ^= 0x01
    return f"{version}:{nonce}:{anon_crypto._b64e(bytes(raw))}"


def standard_vectors():
    print(f"\n[0] 標準測試向量：確認密碼學零件算得正確 (AES-GCM 實作來源：{anon_crypto.gcm().name})")
    ikm, salt, info = bytes([0x0b]) * 22, bytes(range(13)), bytes(range(0xf0, 0xfa))
    check("HKDF-SHA256 符合 RFC 5869 測試案例 1", anon_crypto.hkdf_sha256(ikm, info, 42, salt).hex() ==
          "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865")
    g, zero_key, zero_iv = anon_crypto.gcm(), bytes(32), bytes(12)
    check("AES-256-GCM 符合 NIST (McGrew-Viega) 測試案例 13", g.encrypt(zero_key, zero_iv, b"", b"").hex() ==
          "530f8afbc74536b9a963b4f1c4cb738b")
    check("AES-256-GCM 符合 NIST (McGrew-Viega) 測試案例 14", g.encrypt(zero_key, zero_iv, bytes(16), b"").hex() ==
          "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")
    others = []
    for name, backend in anon_crypto._BACKENDS.items():
        try:
            others.append((name, backend()))
        except (ImportError, OSError) as e:
            print(f"  ⏭  {name} 在這台電腦不能用 ({str(e)[:60]})，略過交叉比對")
    if len(others) == 2:
        key, nonce = os.urandom(32), os.urandom(12)
        (_, a), (_, b) = others
        out_a, out_b = a.encrypt(key, nonce, b"u004", b"aad"), b.encrypt(key, nonce, b"u004", b"aad")
        check("兩種實作來源加密結果一模一樣，也能互相解密",
              out_a == out_b and b.decrypt(key, nonce, out_a, b"aad") == b"u004")


def unit_tests():
    print("\n[1] 加密本身 (AES-256-GCM、HMAC-SHA256)")
    j = {"id": "j001", "group_id": "g001", **anon_crypto.seal_submitter("u002", "g001")}
    check("金鑰檔自動產生在 keys/，不在 data/ 裡", Path(os.environ["COMPLAINT_KEY_FILE"]).exists())
    check("存的欄位裡看不到 u002 (保密)", "u002" not in json.dumps(j), j["submitter_enc"][:40] + "…")
    check("有金鑰可以解回 u002", anon_crypto.open_submitter(j) == "u002")

    j2 = {"id": "j002", "group_id": "g001", **anon_crypto.seal_submitter("u002", "g001")}
    check("同一人加密兩次，密文不同 (隨機 nonce)", j["submitter_enc"] != j2["submitter_enc"])
    check("同一人兩筆，標籤也不同 (看不出兩筆是同一人)", j["submitter_tag"] != j2["submitter_tag"])

    check("is_submitter：本人 u002 → True", anon_crypto.is_submitter(j, "u002"))
    check("is_submitter：別人 u003 → False", not anon_crypto.is_submitter(j, "u003"))

    print("\n[2] 防竄改 (GCM 認證標籤、AAD)")
    bad = dict(j, submitter_enc=tamper(j["submitter_enc"]))
    check("密文被改 1 個位元 → 解密失敗，不會解出錯的人", anon_crypto.open_submitter(bad) is None)
    moved = dict(j, group_id="g999")
    check("密文被搬到別組的紀錄 (AAD 不同) → 解密失敗", anon_crypto.open_submitter(moved) is None)
    check("搬到別組後，標籤也對不上", not anon_crypto.is_submitter(moved, "u002"))
    forged = dict(j, submitter_tag="0" * 64)
    check("偽造的標籤 → 不算本人", not anon_crypto.is_submitter(forged, "u002"))

    print("\n[3] 沒有金鑰就沒辦法")
    os.environ["COMPLAINT_KEY"] = anon_crypto.new_key()        # 換成另一把金鑰 = 攻擊者自己猜的金鑰
    anon_crypto.reset_keys()
    check("用別的金鑰解密 → 失敗", anon_crypto.open_submitter(j) is None)
    check("用別的金鑰算標籤 → 對不上", not anon_crypto.is_submitter(j, "u002"))
    del os.environ["COMPLAINT_KEY"]
    anon_crypto.reset_keys()
    check("換回正確金鑰 → 又可以解", anon_crypto.open_submitter(j) == "u002")

    print("\n[4] 為什麼不用「普通雜湊」SHA-256(user_id)")
    users = [f"u{i:03d}" for i in range(1, 1000)]               # 帳號 ID 很少，攻擊者全部試一次只要幾毫秒
    naive = hashlib.sha256(b"g001|u002").hexdigest()            # 假設當初只存普通雜湊
    guess = next(u for u in users if hashlib.sha256(f"g001|{u}".encode()).hexdigest() == naive)
    check("普通雜湊：攻擊者把 999 個帳號都算一次，就猜出是 u002 (不安全)", guess == "u002")
    nonce, _ = anon_crypto._parse(j["submitter_enc"])
    import hmac as _hmac
    wrong_key = os.urandom(32)
    hits = [u for u in users if _hmac.new(wrong_key, f"v1|g001|{u}|".encode() + nonce,
                                          hashlib.sha256).hexdigest() == j["submitter_tag"]]
    check("HMAC 標籤：沒有金鑰，999 個帳號全試也對不上 (安全)", hits == [])


def end_to_end():
    print("\n[5] 整個系統一起測 (網頁和 MCP 共用的 complaints.py、account.py)")
    import account
    import complaints
    import database
    import setup_group
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        setup_group.demo()                                       # 小明 u001 組長、小華 u002、小美 u003、王教授
    users = {u["account"]: u["id"] for u in database.list_users()}
    leader, xiaohua, xiaomei = users["demo01"], users["demo02"], users["demo03"]
    group_id = database.groups_of_user(leader)[0]["id"]

    result = complaints.submit(xiaohua, group_id, [xiaomei], "not_working", "小美都不回訊息")
    jid = result["judgement"]["id"]
    raw = json.loads((Path(os.environ["DATA_DIR"]) / "judgement.json").read_text(encoding="utf-8"))
    stored = next(r for r in raw if r["id"] == jid)
    check("資料檔裡沒有 submitter 欄位，也找不到小華的 ID", "submitter" not in stored and xiaohua not in json.dumps(stored),
          f"submitter_enc = {stored['submitter_enc'][:40]}…")

    mine = account.judgement_for(xiaohua, stored)
    check("小華 (本人) 在畫面上看得到「是我提的」", mine is not None and mine["submitter"] == xiaohua)
    check("畫面拿到的資料裡沒有密文和標籤", "submitter_enc" not in mine and "submitter_tag" not in mine)
    by_leader = account.judgement_for(leader, stored)
    check("組長看得到這筆反映，但看不到是誰提的", by_leader is not None and by_leader["submitter"] is None)
    check("小美 (被反映的人) 看不到這筆", account.judgement_for(xiaomei, stored) is None)

    account.handle_judgement(leader, jid, status="closed", result="已經和小美談過")
    notes = database.unread_notifications(xiaohua)
    check("結案時，通知有送到提出者小華 (系統用金鑰解密才找得到人)",
          any(n.get("judgement_id") == jid for n in notes))

    print("\n[6] 升級舊資料 (migrate)")
    old = database.add_judgement(group_id, type="complaint", submitter=xiaomei, targets=[xiaohua],
                                 category="other", summary="舊格式的資料", status="open")
    changed = anon_crypto.migrate()
    after = next(j for j in database.list_judgements() if j["id"] == old["id"])
    check("舊的明文 submitter 被改成加密", old["id"] in changed and after.get("submitter") is None
          and anon_crypto.open_submitter(after) == xiaomei)
    check("升級後小美還是看得到自己提的", account.judgement_for(xiaomei, after)["submitter"] == xiaomei)
    check("再跑一次 migrate 不會重複加密", anon_crypto.migrate() == [])


if __name__ == "__main__":
    try:
        from common import configure_stdio
        configure_stdio()
    except Exception:
        pass
    try:
        standard_vectors()
        unit_tests()
        end_to_end()
        print(f"\n全部通過 ({passed} 項)")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
