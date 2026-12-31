import json
import os
import tempfile
import time
import uuid
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

DATA_DIR = Path(os.getenv("NOON_DATA_DIR", "/var/lib/noon-ops"))
KEY_FILE = DATA_DIR / "noon-credentials.fernet"
CREDENTIAL_FILE = DATA_DIR / "noon-credentials.enc"
BASE_URL = "https://noon-api-gateway.noon.partners"
USER_AGENT = "RoyalGhutrahOps/0.1"


class NoonApiError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _fernet() -> Fernet:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not KEY_FILE.exists():
        key = Fernet.generate_key()
        fd, temp_name = tempfile.mkstemp(prefix=".noon-key-", dir=DATA_DIR)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(key)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp_name, KEY_FILE)
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
    os.chmod(KEY_FILE, 0o600)
    return Fernet(KEY_FILE.read_bytes())


def validate_credentials(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise NoonApiError("INVALID_CREDENTIALS", "凭证文件必须是 JSON 对象")
    key_id = str(raw.get("key_id", "")).strip()
    project_code = str(raw.get("project_code", "")).strip()
    private_key = raw.get("private_key")
    if not key_id or not project_code or not isinstance(private_key, str):
        raise NoonApiError("INVALID_CREDENTIALS", "缺少 key_id、project_code 或 private_key 字段")
    if len(key_id) > 256 or len(project_code) > 128 or len(private_key) > 24000:
        raise NoonApiError("INVALID_CREDENTIALS", "凭证字段长度超出允许范围")
    try:
        parsed = serialization.load_pem_private_key(private_key.encode("utf-8"), password=None)
    except Exception:
        raise NoonApiError("INVALID_PRIVATE_KEY", "private_key 不是有效的 PEM 私钥") from None
    if not isinstance(parsed, rsa.RSAPrivateKey):
        raise NoonApiError("INVALID_PRIVATE_KEY", "Noon Service Account 要求 RSA 私钥")
    return {"key_id": key_id, "project_code": project_code, "private_key": private_key}


def key_id_hint(value: str) -> str:
    return value[:4] + "…" + value[-4:] if len(value) > 10 else "已配置"


def save_credentials(raw: dict) -> dict:
    credentials = validate_credentials(raw)
    encrypted = _fernet().encrypt(json.dumps(credentials, separators=(",", ":")).encode("utf-8"))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".noon-credentials-", dir=DATA_DIR)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, CREDENTIAL_FILE)
        os.chmod(CREDENTIAL_FILE, 0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return {"configured": True, "key_id_hint": key_id_hint(credentials["key_id"]),
            "project_code": credentials["project_code"]}


def credential_status() -> dict:
    if not CREDENTIAL_FILE.exists():
        return {"configured": False}
    try:
        raw = json.loads(_fernet().decrypt(CREDENTIAL_FILE.read_bytes()).decode("utf-8"))
        return {"configured": True, "key_id_hint": key_id_hint(raw["key_id"]),
                "project_code": raw["project_code"]}
    except Exception:
        return {"configured": False, "error": "凭证存储无法解密，请重新录入"}


def _credentials() -> dict:
    if not CREDENTIAL_FILE.exists():
        raise NoonApiError("NOT_CONFIGURED", "尚未录入 Noon Service Account 凭证")
    try:
        return json.loads(_fernet().decrypt(CREDENTIAL_FILE.read_bytes()).decode("utf-8"))
    except Exception:
        raise NoonApiError("CREDENTIAL_STORE_ERROR", "凭证存储解密失败") from None


def _request(opener, method: str, path: str, payload: dict | None = None, headers: dict | None = None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {
        "User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json",
    }
    if headers:
        request_headers.update(headers)
    request = Request(BASE_URL + path, data=body, method=method, headers=request_headers)
    try:
        with opener.open(request, timeout=20) as response:
            content = response.read(2 * 1024 * 1024 + 1)
            if len(content) > 2 * 1024 * 1024:
                raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon API 响应超过允许大小")
            decoded = json.loads(content.decode("utf-8")) if content else {}
            if not isinstance(decoded, dict):
                raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon API 返回了非对象 JSON 响应")
            return response.status, decoded
    except HTTPError as exc:
        raise NoonApiError("UPSTREAM_HTTP_" + str(exc.code), "Noon API 返回 HTTP " + str(exc.code)) from None
    except (URLError, TimeoutError):
        raise NoonApiError("UPSTREAM_UNAVAILABLE", "无法连接 Noon API，请检查服务器网络后重试") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon API 返回了无法解析的响应") from None


def authenticated_session():
    credentials = _credentials()
    token = jwt.encode({"sub": credentials["key_id"], "iat": int(time.time()),
                        "jti": str(uuid.uuid4())}, credentials["private_key"], algorithm="RS256")
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    _request(opener, "POST", "/identity/public/v1/api/login", {
        "token": token, "default_project_code": credentials["project_code"],
    })
    return opener, credentials["project_code"]


def test_connection() -> dict:
    opener, project_code = authenticated_session()
    _request(opener, "GET", "/identity/v1/whoami")
    # The whoami payload may contain account/person details; connection checks
    # need only prove the authenticated read succeeded.
    return {"authenticated": True, "project_code": project_code, "identity_verified": True}


def list_warehouses(
    fulfillment_system_code: str | None = None, next_token: str | None = None
) -> dict:
    opener, _ = authenticated_session()
    payload = {"next_token": next_token or "", "filters": {}}
    if fulfillment_system_code:
        payload["filters"]["fulfillment_system_code"] = fulfillment_system_code
    warehouses, cursor, pages = [], payload["next_token"], 0
    seen_cursors = set()
    while pages < 10:
        if cursor:
            if cursor in seen_cursors:
                raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Warehouse API 重复返回分页游标")
            seen_cursors.add(cursor)
        payload["next_token"] = cursor
        _, result = _request(opener, "POST", "/warehouse-platform/v1/warehouses/list", payload)
        # A missing collection is not an empty page: treating it as empty would
        # silently report a successful, complete warehouse discovery when the
        # upstream response contract has changed or is malformed.
        if "warehouses" not in result:
            raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Warehouse API 响应缺少 warehouses 字段")
        page = result["warehouses"]
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Warehouse API 未返回有效仓库列表")
        warehouses.extend(page)
        cursor = result.get("next_token") or ""
        if not isinstance(cursor, str):
            raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Warehouse API 返回了无效分页游标")
        pages += 1
        if not cursor:
            break
    return {
        "warehouses": warehouses, "pages": pages,
        "has_more": bool(cursor), "next_token": cursor or None,
    }


def batch_get_pricing(items: list[dict]) -> dict:
    opener, _ = authenticated_session()
    _, result = _request(opener, "POST", "/pricing/v1/pricing/get", {"items": items})
    return result


def get_product_offers(partner_sku: str) -> dict:
    from urllib.parse import quote

    opener, _ = authenticated_session()
    safe_sku = quote(partner_sku, safe="")
    _, result = _request(opener, "GET", f"/offer/v1/product/{safe_sku}")
    return result


# Content API: category discovery, product submission and listing review status.
def list_content_categories() -> dict:
    opener, _ = authenticated_session()
    _, result = _request(opener, "POST", "/content/v1/categories/list", {})
    categories = result.get("categories")
    if not isinstance(categories, list):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Content API 未返回有效类目列表")
    return {"categories": categories}


def list_content_category_attributes(category_code: str) -> dict:
    opener, project_code = authenticated_session()
    _, result = _request(opener, "POST", "/content/v1/categories/attributes/list",
                         {"category_code": category_code}, {"X-Project": project_code})
    attributes = result.get("attributes")
    if not isinstance(attributes, list):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Content API 未返回有效类目属性")
    return {"category_code": category_code, "attributes": attributes}


def upsert_content_product(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise NoonApiError("INVALID_PRODUCT", "商品资料必须是 JSON 对象")
    skus = payload.get("skus")
    if not isinstance(skus, list) or not 1 <= len(skus) <= 50:
        raise NoonApiError("INVALID_PRODUCT", "商品必须包含 1–50 个 SKU 变体")
    seen = set()
    for item in skus:
        if not isinstance(item, dict):
            raise NoonApiError("INVALID_PRODUCT", "SKU 变体格式不正确")
        partner_sku = item.get("partner_sku")
        if not isinstance(partner_sku, str) or not partner_sku.strip() or len(partner_sku) > 128:
            raise NoonApiError("INVALID_PRODUCT", "每个 SKU 都必须包含有效 partner_sku")
        if partner_sku in seen:
            raise NoonApiError("INVALID_PRODUCT", "同一商品中的 partner_sku 不能重复")
        seen.add(partner_sku)
    category = payload.get("category")
    if not isinstance(category, str) or not category.strip():
        raise NoonApiError("INVALID_PRODUCT", "必须选择 Noon 官方类目")
    brand = payload.get("brand")
    if not isinstance(brand, str) or not brand.strip():
        raise NoonApiError("INVALID_PRODUCT", "必须提供真实品牌名称；无品牌商品请按 Noon 类目规则选择无品牌选项")
    images = payload.get("images", [])
    if not isinstance(images, list) or not 1 <= len(images) <= 20:
        raise NoonApiError("INVALID_PRODUCT", "商品图片列表格式不正确")
    for image in images:
        url = image.get("url") if isinstance(image, dict) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise NoonApiError("INVALID_PRODUCT", "商品图片必须使用可公开访问的 HTTPS 图片地址")
    attributes = payload.get("attributes")
    if not isinstance(attributes, dict) or "product_title" not in attributes:
        raise NoonApiError("INVALID_PRODUCT", "必须提供商品标题属性")
    # Fetch the authoritative category schema before any product-create call.
    # If this read-only preflight is unavailable, fail closed without dispatching
    # the create request; the caller may safely retry after the schema is reachable.
    try:
        category_schema = list_content_category_attributes(category)
    except NoonApiError as exc:
        raise NoonApiError(
            "PRE_SUBMISSION_CHECK_FAILED",
            "无法读取 Noon 官方类目必填属性，未提交商品创建请求；请稍后重试。"
        ) from exc

    mandatory = []
    schema_by_code = {}
    for attribute in category_schema["attributes"]:
        if not isinstance(attribute, dict):
            raise NoonApiError("PRE_SUBMISSION_CHECK_FAILED", "Noon 类目属性格式无效，未提交商品创建请求")
        code = attribute.get("attribute_code")
        if not isinstance(code, str) or not code.strip():
            raise NoonApiError("PRE_SUBMISSION_CHECK_FAILED", "Noon 类目属性缺少 attribute_code，未提交商品创建请求")
        code = code.strip()
        if code in schema_by_code:
            raise NoonApiError("PRE_SUBMISSION_CHECK_FAILED", "Noon 类目属性包含重复 attribute_code，未提交商品创建请求")
        schema_by_code[code] = attribute
        required = attribute.get("is_mandatory") is True or str(
            attribute.get("is_mandatory", "")
        ).strip().lower() in {"true", "1", "yes"}
        if required:
            mandatory.append(code)
    unknown_attributes = sorted(set(attributes) - set(schema_by_code))
    if unknown_attributes:
        raise NoonApiError(
            "INVALID_PRODUCT",
            "商品资料包含不属于当前 Noon 官方类目的属性：" + ", ".join(unknown_attributes)
        )

    def has_value(value):
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, dict):
            if "values" in value:
                values = value.get("values")
                if not isinstance(values, list):
                    return False
                return any(
                    has_value(item.get("value")) if isinstance(item, dict) and "value" in item
                    else has_value(item)
                    for item in values
                )
            if "value" in value:
                return has_value(value.get("value"))
            return any(has_value(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return any(has_value(item) for item in value)
        return True

    missing = [code for code in mandatory if not has_value(attributes.get(code))]
    if missing:
        raise NoonApiError(
            "INVALID_PRODUCT",
            "缺少 Noon 官方类目必填属性或属性值为空：" + ", ".join(missing)
        )

    def iter_attribute_values(value):
        if isinstance(value, dict):
            if "values" in value:
                entries = value.get("values")
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict) and "value" in entry:
                            yield from iter_attribute_values(entry["value"])
                        else:
                            yield from iter_attribute_values(entry)
                return
            if "value" in value:
                yield from iter_attribute_values(value["value"])
                return
            for nested in value.values():
                yield from iter_attribute_values(nested)
            return
        if isinstance(value, (list, tuple)):
            for nested in value:
                yield from iter_attribute_values(nested)
            return
        yield value

    # SELECT attributes must use Noon-owned option codes. A non-empty value
    # alone is not sufficient: silently accepting a display label or a stale
    # code would submit a product that Noon cannot validate.
    for code, attribute in schema_by_code.items():
        if attribute.get("attribute_type") != "ATTRIBUTE_TYPE_SELECT":
            continue
        submitted = list(iter_attribute_values(attributes.get(code)))
        if not submitted:
            continue
        allowed = attribute.get("attribute_options")
        if (
            not isinstance(allowed, list) or not allowed
            or any(not isinstance(value, str) or not value.strip() for value in allowed)
            or len(allowed) != len(set(allowed))
        ):
            raise NoonApiError(
                "PRE_SUBMISSION_CHECK_FAILED",
                f"Noon 类目属性 {code} 的官方选项列表缺失或无效，未提交商品创建请求"
            )
        invalid = [value for value in submitted if not isinstance(value, str) or value not in allowed]
        if invalid:
            raise NoonApiError(
                "INVALID_PRODUCT",
                f"Noon 类目属性 {code} 必须使用官方选项代码；当前提交值不在允许范围内"
            )

    opener, project_code = authenticated_session()
    _, result = _request(opener, "POST", "/content/v1/product/upsert", payload,
                         {"X-Project": project_code})
    status = result.get("status") or {}
    if not isinstance(status, dict):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 商品创建接口返回的状态格式无效")
    if status.get("status_id") not in (0, 3):
        raise NoonApiError("CONTENT_SUBMISSION_REJECTED", str(status.get("message") or "Noon 未接受商品资料")[:400])
    if not result.get("sku_parent"):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 未返回 sku_parent，无法确认商品是否已创建")
    return result


def get_content_product(sku_parent: str) -> dict:
    if not isinstance(sku_parent, str) or not sku_parent.strip() or len(sku_parent) > 128:
        raise NoonApiError("INVALID_SKU_PARENT", "sku_parent 格式不正确")
    opener, _ = authenticated_session()
    # GetContent is project-scoped by the authenticated session; unlike
    # UpsertProduct and ListCategoryAttributes, its documented request does
    # not include X-Project. Sending that header causes HTTP 400.
    _, result = _request(opener, "POST", "/content/v1/product/content/get",
                         {"sku_parent": sku_parent})
    return result


# Noon Reports API: category discovery is read-only; export creation is an explicit live write.
def list_export_categories() -> dict:
    opener, _ = authenticated_session()
    _, result = _request(opener, "GET", "/impex/v1/export/category/list")
    categories = result.get("export_categories")
    if not isinstance(categories, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("export_category_code"), str)
        or not item["export_category_code"].strip()
        or len(item["export_category_code"]) > 128
        for item in categories
    ):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon Reports API 返回了无效的导出类别列表")
    return {"export_categories": categories}


def _validate_report_download_url(download_url: object) -> None:
    if download_url is None:
        return
    if not isinstance(download_url, str) or len(download_url) > 4096:
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 返回的报表下载地址格式无效")
    try:
        parsed_url = urlsplit(download_url)
        valid_download_url = (
            parsed_url.scheme == "https"
            and bool(parsed_url.hostname)
            and parsed_url.username is None
            and parsed_url.password is None
            and parsed_url.fragment == ""
            and parsed_url.port in (None, 443)
        )
    except ValueError:
        valid_download_url = False
    if not valid_download_url:
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 返回的报表下载地址必须是安全的 HTTPS 地址")


def create_export(export_category_code: str, params: dict) -> dict:
    if not isinstance(export_category_code, str) or not export_category_code.strip() or len(export_category_code) > 128:
        raise NoonApiError("INVALID_EXPORT_CATEGORY", "export_category_code 格式不正确")
    if not isinstance(params, dict):
        raise NoonApiError("INVALID_EXPORT_PARAMS", "导出参数必须是 JSON 对象")
    opener, _ = authenticated_session()
    _, result = _request(opener, "POST", "/impex/v1/export/create", {
        "export_category_code": export_category_code.strip(), "params": params
    })
    export_code = result.get("export_code")
    if not isinstance(export_code, str) or not export_code.strip() or export_code != export_code.strip():
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 未返回有效 export_code，无法确认导出任务已创建")
    export_status = result.get("export_status")
    if export_status is not None and (
        not isinstance(export_status, str) or not export_status.strip()
    ):
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 返回的导出任务状态格式无效")
    _validate_report_download_url(result.get("download_url"))
    return result


def get_export_status(export_code: str) -> dict:
    if not isinstance(export_code, str) or not export_code.strip() or len(export_code) > 128:
        raise NoonApiError("INVALID_EXPORT_CODE", "export_code 格式不正确")
    opener, _ = authenticated_session()
    _, result = _request(opener, "POST", "/impex/v1/export/status", {"export_code": export_code})
    if result.get("export_code") != export_code:
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 返回的导出任务编号不匹配")
    export_status = result.get("export_status")
    if not isinstance(export_status, str) or not export_status.strip():
        raise NoonApiError("UPSTREAM_INVALID_RESPONSE", "Noon 未返回有效的导出任务状态")
    _validate_report_download_url(result.get("download_url"))
    return result
