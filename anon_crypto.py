"""
anon_crypto.py  匿名反映的「資料層匿名」(E1)：提出者加密後才存檔

為什麼需要：
  原本的匿名只做在畫面上 (account.judgement_for 把 submitter 換成 None)，
  data/judgement.json 裡還是明文 "submitter": "u002"。
  任何能打開資料檔的人 (管理員、伺服器管理者、拿到備份或 repo 的人) 都看得到是誰檢舉了誰。
  這裡讓「只拿到資料檔」的人看不出提出者；要知道是誰，必須同時拿到另外保管的金鑰。

存進 judgement.json 的樣子 (取代原本的 "submitter": "u002")：
  "submitter_enc": "v1:<nonce>:<密文>"    AES-256-GCM 加密的 user_id；結案時要通知提出者才解密
  "submitter_tag": "<64 個十六進位字>"     HMAC-SHA256 標籤；「這筆是不是我提的」不用解密就能檢查

用到的密碼學 (都是標準做法，不自己發明演算法)：
  1. HKDF-SHA256   從一把主金鑰分出「加密用」和「標籤用」兩把子金鑰 (一把金鑰只做一件事)
  2. AES-256-GCM   認證加密 (AEAD)：同時保密 + 防竄改；每次用新的隨機 nonce
                   AAD (附加認證資料) 綁上 group_id：密文被搬到別組的紀錄就解不開
  3. HMAC-SHA256   有金鑰的雜湊：沒有金鑰就算不出標籤，所以無法用「把每個帳號都算一次」來猜出是誰
                   標籤裡混入這筆的 nonce：同一個人提兩次，標籤也不一樣 (看不出「這兩筆是同一人」)
  4. hmac.compare_digest  定值時間比較，避免從比較花的時間猜出標籤

AES-GCM 由誰來算 (兩種「實作來源」，演算法和存檔格式完全一樣，可以互相解密)：
  1. cryptography 套件 (pip 裝的)
  2. Python 內建的 OpenSSL (用 ctypes 呼叫；pip 走 HTTPS 用的就是它)
  先試 1，載入失敗 (例如 Windows「智慧型應用程式控制」擋掉它沒簽章的 DLL) 就自動改用 2。
  HKDF、HMAC 只用 Python 標準函式庫 (hmac、hashlib)，不需要任何套件。
  怎麼確定算得對：test_anon_crypto.py 用 RFC 5869 和 NIST 公布的標準測試向量檢查。
  環境變數 ANON_CRYPTO_BACKEND=openssl 或 cryptography 可以指定用哪一個 (測試用)。

金鑰從哪來 (依序)：
  1. 環境變數 COMPLAINT_KEY (放在 .env)：32 bytes 的 base64，用 python anon_crypto.py new-key 產生
  2. 檔案 keys/complaint.key (或環境變數 COMPLAINT_KEY_FILE 指定的位置)：
     都沒有時第一次用會自動產生，方便 demo；這個資料夾已經在 .gitignore 裡，不會上傳
  金鑰和 data/ 分開放，才有意義：只偷到資料檔解不開。
  ⚠️ 金鑰弄丟 = 舊反映的提出者永遠解不開 (結案通知送不到)；請備份，但不要放進 git。

做不到的事 (誠實說明)：
  同時拿到金鑰和資料檔的人 (例如能登入伺服器的人) 還是能解密；
  被反映的人、內容、時間仍是明文 (處理的人需要看)；用寫作風格或時間推測提出者，加密也擋不住。

用法 (complaints.py、account.py 這樣接)：
    database.add_judgement(..., **anon_crypto.seal_submitter(actor, group_id))   # 存檔前加密
    anon_crypto.is_submitter(judgement, user_id)    # 這筆是不是 user_id 提的 (用標籤，不解密)
    anon_crypto.open_submitter(judgement)           # 解密拿出提出者 (只有結案通知用)
    anon_crypto.public_view(judgement, viewer)      # 給畫面的版本：拿掉密文和標籤，本人才看得到 submitter

指令：
  python anon_crypto.py new-key    產生一把新金鑰 (貼到 .env 的 COMPLAINT_KEY=)
  python anon_crypto.py inspect    用「只偷到資料檔的人」的角度看 judgement.json 裡的提出者欄位
  python anon_crypto.py migrate    把舊資料裡的明文 submitter 改成加密 (升級時跑一次)
自我測試：python test_anon_crypto.py
"""
import base64
import hashlib
import hmac
import os
import sys
from pathlib import Path

import ctypes
import ctypes.util

VERSION = "v1"                     # 格式版本：以後換演算法或金鑰時，舊資料還認得出來
KEY_ENV = "COMPLAINT_KEY"
KEY_FILE_ENV = "COMPLAINT_KEY_FILE"
DEFAULT_KEY_FILE = Path(__file__).resolve().parent / "keys" / "complaint.key"
KEY_BYTES = 32                     # 256 位元
NONCE_BYTES = 12                   # GCM 標準的 96 位元 nonce

_subkeys = None                    # (加密子金鑰, 標籤子金鑰)，第一次用時算好


class KeyFormatError(Exception):
    """金鑰格式不對 (不是 32 bytes 的 base64)"""


class DecryptError(Exception):
    """解密失敗：密文或認證標籤被改過、AAD 不同、或金鑰不對 (GCM 驗證不通過)"""


# ===== 0. 密碼學零件：HKDF (標準函式庫)、AES-256-GCM (兩種實作來源) =====
def hkdf_sha256(ikm: bytes, info: bytes, length: int = 32, salt: bytes = b"") -> bytes:
    """RFC 5869 HKDF：先 extract (把金鑰材料濃縮成 PRK)，再 expand (依 info 展開成需要的長度)"""
    prk = hmac.new(salt or b"\x00" * hashlib.sha256().digest_size, ikm, hashlib.sha256).digest()
    okm, block, counter = b"", b"", 1
    while len(okm) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        okm += block
        counter += 1
    return okm[:length]


class _CryptographyGCM:
    """實作來源 1：cryptography 套件"""
    name = "cryptography 套件"

    def __init__(self):
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self._aesgcm, self._invalid = AESGCM, InvalidTag

    def encrypt(self, key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes:
        return self._aesgcm(key).encrypt(nonce, plaintext, aad)

    def decrypt(self, key: bytes, nonce: bytes, data: bytes, aad: bytes) -> bytes:
        try:
            return self._aesgcm(key).decrypt(nonce, data, aad)
        except self._invalid:
            raise DecryptError("GCM 驗證不通過") from None


def _find_libcrypto():
    """找到 Python 自己的 _ssl 用的 OpenSSL libcrypto (Windows 在 Python 安裝資料夾的 DLLs 裡)"""
    import _ssl                                          # 先載入 Python 自己的 OpenSSL
    candidates = []
    if os.name == "nt":
        folders = {Path(sys.base_prefix) / "DLLs", Path(sys.prefix) / "DLLs", Path(_ssl.__file__).parent}
        for folder in folders:
            candidates += sorted(folder.glob("libcrypto*.dll"), reverse=True)
    else:
        found = ctypes.util.find_library("crypto")
        candidates += ([found] if found else []) + ["libcrypto.so.3", "libcrypto.so.1.1"]
        candidates += sorted(Path(sys.base_prefix, "lib").glob("libcrypto*.dylib"), reverse=True)
    for candidate in candidates:
        try:
            lib = ctypes.CDLL(str(candidate))
            lib.EVP_aes_256_gcm                              # 確認有我們要的函式
            return lib
        except (OSError, AttributeError):
            continue
    raise ImportError("找不到 Python 內建的 OpenSSL (libcrypto)")


class _OpenSSLGCM:
    """實作來源 2：Python 內建的 OpenSSL，用 ctypes 呼叫 EVP 介面 (OpenSSL 1.1 和 3.x 都有)"""
    name = "Python 內建的 OpenSSL"
    _SET_IVLEN, _GET_TAG, _SET_TAG = 0x9, 0x10, 0x11       # EVP_CTRL_GCM_* 常數
    TAG_BYTES = 16

    def __init__(self):
        lib = _find_libcrypto()
        vp, ci, pci = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
        signatures = {                                       # 64 位元系統一定要寫清楚型別，指標才不會被截斷
            "EVP_CIPHER_CTX_new": ([], vp), "EVP_CIPHER_CTX_free": ([vp], None), "EVP_aes_256_gcm": ([], vp),
            "EVP_EncryptInit_ex": ([vp, vp, vp, vp, vp], ci), "EVP_DecryptInit_ex": ([vp, vp, vp, vp, vp], ci),
            "EVP_EncryptUpdate": ([vp, vp, pci, vp, ci], ci), "EVP_DecryptUpdate": ([vp, vp, pci, vp, ci], ci),
            "EVP_EncryptFinal_ex": ([vp, vp, pci], ci), "EVP_DecryptFinal_ex": ([vp, vp, pci], ci),
            "EVP_CIPHER_CTX_ctrl": ([vp, ci, ci, vp], ci)}
        for name, (args, result) in signatures.items():
            function = getattr(lib, name)
            function.argtypes, function.restype = args, result
        self._lib = lib

    @staticmethod
    def _buffer(data: bytes):
        return ctypes.create_string_buffer(data, max(len(data), 1))

    def _run(self, encrypt: bool, key: bytes, nonce: bytes, data: bytes, aad: bytes, tag: bytes = b"") -> bytes:
        lib = self._lib
        prefix = "EVP_Encrypt" if encrypt else "EVP_Decrypt"
        init, update, final = (getattr(lib, prefix + s) for s in ("Init_ex", "Update", "Final_ex"))
        ctx = lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise MemoryError("OpenSSL 無法建立加密環境")
        buffers = [self._buffer(x) for x in (key, nonce, aad, data, tag)]
        key_b, nonce_b, aad_b, data_b, tag_b = buffers
        out = ctypes.create_string_buffer(len(data) + 16)
        length, extra = ctypes.c_int(0), ctypes.c_int(0)
        try:
            ok = (init(ctx, lib.EVP_aes_256_gcm(), None, None, None) == 1
                  and lib.EVP_CIPHER_CTX_ctrl(ctx, self._SET_IVLEN, len(nonce), None) == 1
                  and init(ctx, None, None, ctypes.addressof(key_b), ctypes.addressof(nonce_b)) == 1
                  and (not aad or update(ctx, None, ctypes.byref(length), ctypes.addressof(aad_b), len(aad)) == 1)
                  and update(ctx, ctypes.addressof(out), ctypes.byref(length), ctypes.addressof(data_b), len(data)) == 1)
            if not ok:
                raise DecryptError("OpenSSL 加解密設定失敗")
            if encrypt:
                if final(ctx, ctypes.addressof(out) + length.value, ctypes.byref(extra)) != 1:
                    raise DecryptError("OpenSSL 加密失敗")
                tag_out = ctypes.create_string_buffer(self.TAG_BYTES)
                lib.EVP_CIPHER_CTX_ctrl(ctx, self._GET_TAG, self.TAG_BYTES, ctypes.addressof(tag_out))
                return out.raw[:length.value + extra.value] + tag_out.raw
            lib.EVP_CIPHER_CTX_ctrl(ctx, self._SET_TAG, len(tag), ctypes.addressof(tag_b))
            if final(ctx, ctypes.addressof(out) + length.value, ctypes.byref(extra)) != 1:   # 這裡檢查認證標籤
                raise DecryptError("GCM 驗證不通過")
            return out.raw[:length.value + extra.value]
        finally:
            lib.EVP_CIPHER_CTX_free(ctx)

    def encrypt(self, key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes:
        return self._run(True, key, nonce, plaintext, aad)

    def decrypt(self, key: bytes, nonce: bytes, data: bytes, aad: bytes) -> bytes:
        if len(data) < self.TAG_BYTES:
            raise DecryptError("密文太短")
        return self._run(False, key, nonce, data[:-self.TAG_BYTES], aad, data[-self.TAG_BYTES:])


_BACKENDS = {"cryptography": _CryptographyGCM, "openssl": _OpenSSLGCM}
_gcm_backend = None


def gcm():
    """選一個能用的 AES-GCM 實作來源 (只選一次)"""
    global _gcm_backend
    if _gcm_backend is None:
        wanted = (os.getenv("ANON_CRYPTO_BACKEND") or "").strip().lower()
        order = [wanted] if wanted in _BACKENDS else ["cryptography", "openssl"]
        errors = []
        for name in order:
            try:
                _gcm_backend = _BACKENDS[name]()
                break
            except (ImportError, OSError) as e:              # 例如 DLL 被「應用程式控制原則」封鎖
                errors.append(f"{name}: {e}")
        if _gcm_backend is None:
            raise RuntimeError("沒有可用的 AES-GCM 實作：" + "；".join(errors))
    return _gcm_backend


# ===== 1. 金鑰 =====
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def new_key() -> str:
    """產生一把新的主金鑰 (base64 文字)。os.urandom 是作業系統的密碼學安全亂數"""
    return _b64e(os.urandom(KEY_BYTES))


def _decode_key(text: str, where: str) -> bytes:
    try:
        raw = _b64d(text.strip())
    except (ValueError, UnicodeError):
        raw = b""
    if len(raw) != KEY_BYTES:
        raise KeyFormatError(f"{where} 不是正確的金鑰 (要 {KEY_BYTES} bytes 的 base64)，請用 python anon_crypto.py new-key 產生")
    return raw


def _key_file() -> Path:
    return Path(os.getenv(KEY_FILE_ENV) or DEFAULT_KEY_FILE)


def _load_env():
    try:
        from common import load_project_env          # 跟專案其他地方一樣讀 .env
        load_project_env()
    except Exception:                                  # 沒裝 python-dotenv 也能用 (直接看系統環境變數)
        pass


def _master_key() -> bytes:
    """主金鑰：先看 COMPLAINT_KEY，再看金鑰檔；都沒有就產生一個金鑰檔"""
    _load_env()
    text = os.getenv(KEY_ENV)
    if text:
        return _decode_key(text, f"環境變數 {KEY_ENV}")
    path = _key_file()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # O_EXCL：檔案已存在就失敗，網頁和好幾個 MCP server 同時第一次啟動時，只會有一個人產生金鑰
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(new_key() + "\n")
            print(f"[anon_crypto] 第一次使用：已產生匿名反映金鑰 {path} (請備份，不要上傳到 git)", file=sys.stderr)
        except FileExistsError:
            pass
    return _decode_key(path.read_text(encoding="ascii"), f"金鑰檔 {path}")


def _keys() -> tuple:
    """用 HKDF 從主金鑰分出兩把子金鑰：info 不同，分出來的金鑰就互相獨立"""
    global _subkeys
    if _subkeys is None:
        master = _master_key()

        def derive(purpose: str) -> bytes:
            return hkdf_sha256(master, f"AIagentMCP06/complaint-submitter/{purpose}/{VERSION}".encode(), KEY_BYTES)

        _subkeys = (derive("encrypt"), derive("tag"))
    return _subkeys


def reset_keys():
    """換金鑰 (測試用)：下次使用時重新讀"""
    global _subkeys
    _subkeys = None


# ===== 2. 加密、標籤 =====
def _aad(group_id: str) -> bytes:
    """附加認證資料：不加密、不存進密文，但解密時必須一模一樣，否則失敗 → 密文被綁在這一組"""
    return f"complaint-submitter|{VERSION}|{group_id}".encode()


def _tag(user_id: str, group_id: str, nonce: bytes) -> str:
    """HMAC-SHA256(標籤子金鑰, 版本|小組|使用者|nonce)；混入 nonce，同一人的不同反映標籤也不同"""
    _, tag_key = _keys()
    message = f"{VERSION}|{group_id}|{user_id}|".encode() + nonce
    return hmac.new(tag_key, message, hashlib.sha256).hexdigest()


def seal_submitter(user_id: str, group_id: str) -> dict:
    """存檔前呼叫：回傳要存進 judgement 的兩個欄位 (不包含明文 submitter)"""
    enc_key, _ = _keys()
    nonce = os.urandom(NONCE_BYTES)            # 每次都新的隨機 nonce：同一把金鑰絕對不能重複用同一個 nonce
    ciphertext = gcm().encrypt(enc_key, nonce, user_id.encode(), _aad(group_id))   # 密文最後 16 bytes 是認證標籤
    return {"submitter_enc": f"{VERSION}:{_b64e(nonce)}:{_b64e(ciphertext)}",
            "submitter_tag": _tag(user_id, group_id, nonce)}


def _parse(sealed: str) -> tuple:
    version, nonce, ciphertext = sealed.split(":")
    if version != VERSION:
        raise ValueError(f"不認得的格式版本 {version}")
    return _b64d(nonce), _b64d(ciphertext)


def is_submitter(judgement: dict, user_id: str) -> bool:
    """這筆是不是 user_id 提的：重算標籤再比對，不用解密 (舊的明文資料直接比)"""
    if not user_id or not judgement:
        return False
    sealed, tag = judgement.get("submitter_enc"), judgement.get("submitter_tag")
    if sealed and tag:
        try:
            nonce, _ = _parse(sealed)
        except ValueError:
            return False
        expected = _tag(user_id, judgement.get("group_id") or "", nonce)
        return hmac.compare_digest(tag, expected)   # 定值時間比較
    return judgement.get("submitter") == user_id


def open_submitter(judgement: dict):
    """解密拿出提出者 user_id；被竄改、搬到別組、金鑰不對都會失敗，回傳 None (不讓程式當掉)"""
    sealed = (judgement or {}).get("submitter_enc")
    if not sealed:
        return (judgement or {}).get("submitter")      # 舊資料 (還沒 migrate)
    enc_key, _ = _keys()
    try:
        nonce, ciphertext = _parse(sealed)
        plain = gcm().decrypt(enc_key, nonce, ciphertext, _aad(judgement.get("group_id") or ""))
        return plain.decode()
    except (DecryptError, ValueError):
        print(f"[anon_crypto] 反映 {judgement.get('id')} 的提出者解不開 (資料被改過或金鑰不對)", file=sys.stderr)
        return None


def public_view(judgement: dict, viewer: str) -> dict:
    """給畫面和 MCP 的版本：拿掉密文與標籤；只有提出者本人看得到 submitter (= 自己)，其他人是 None"""
    result = {k: v for k, v in judgement.items() if k not in ("submitter_enc", "submitter_tag")}
    result["submitter"] = viewer if is_submitter(judgement, viewer) else None
    return result


# ===== 3. 升級舊資料、檢視 =====
def migrate() -> list:
    """把 judgement.json 裡的明文 submitter 改成加密欄位；回傳改了哪些 ID"""
    import database
    changed = []
    for j in database.list_judgements():
        if j.get("submitter") and not j.get("submitter_enc"):
            database.update_judgement(j["id"], submitter=None, **seal_submitter(j["submitter"], j["group_id"]))
            changed.append(j["id"])
    return changed


def inspect_file() -> list:
    """不用金鑰，直接看資料檔：只偷到 judgement.json 的人看到的提出者欄位"""
    import json
    import database
    path = database.DATA_DIR / "judgement.json"
    if not path.exists():
        return []
    rows = []
    for j in json.loads(path.read_text(encoding="utf-8")):
        rows.append({"id": j.get("id"), "type": j.get("type"), "submitter": j.get("submitter"),
                     "submitter_enc": j.get("submitter_enc"), "submitter_tag": j.get("submitter_tag")})
    return rows


def main(argv: list) -> int:
    command = argv[0] if argv else ""
    if command == "new-key":
        print(f"{KEY_ENV}={new_key()}")
        print("把上面這行加到 .env (不要上傳到 git)。已經有反映資料時不要換金鑰，舊的會解不開。", file=sys.stderr)
    elif command == "migrate":
        changed = migrate()
        print(f"已加密 {len(changed)} 筆舊反映的提出者：{', '.join(changed) or '(沒有需要改的)'}")
    elif command == "inspect":
        rows = inspect_file()
        print(f"(AES-GCM 實作來源：{gcm().name})")
        print("用「只偷到 data/judgement.json 的人」的角度看提出者欄位：")
        for r in rows:
            short = lambda s: (s[:28] + "…") if s and len(s) > 28 else s
            print(f"  {r['id']} ({r['type']})  submitter={r['submitter']!r}  "
                  f"submitter_enc={short(r['submitter_enc'])!r}  submitter_tag={short(r['submitter_tag'])!r}")
        if not rows:
            print("  (還沒有任何衝突或反映)")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    try:
        from common import configure_stdio             # Windows 終端機印中文
        configure_stdio()
    except Exception:
        pass
    sys.exit(main(sys.argv[1:]))
