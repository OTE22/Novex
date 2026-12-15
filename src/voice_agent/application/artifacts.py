"""Accept bounded inline artifacts returned by trusted external tools."""
import base64
import binascii
from hashlib import sha256
import json
import re


def tool_payload(result):
    """Read structured MCP content or a single JSON-encoded text block."""
    if isinstance(result, list) and len(result) == 1 and isinstance(result[0], str):
        try:
            return json.loads(result[0])
        except ValueError:
            pass
    return result


IMAGE_NAME = re.compile(r".+\.(png|jpg|jpeg|webp)", re.I)
# Screenshots are larger than the small files sandbox jobs return, so images get a larger, still bounded size.
IMAGE_BYTES, FILE_BYTES = 2 * 1024 * 1024, 65536


USER_IMAGES = 4
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def user_images(images, key):
    """Validate images a person attached to a message. Returns artifact records and the metadata kept in state.

    Images are stored like tool screenshots: at most four PNG, JPEG or WebP images of 2 MiB each, keyed by the
    turn's command ID so a retried submission stores nothing twice."""
    if not images:
        return [], []
    if not isinstance(images, list) or len(images) > USER_IMAGES:
        raise ValueError(f"Attach at most {USER_IMAGES} images to one message.")
    tag = sha256(key.encode()).hexdigest()[:12]
    records, metadata = [], []
    for index, image in enumerate(images, 1):
        extension = IMAGE_TYPES.get(image.get("media_type")) if isinstance(image, dict) else None
        encoded = image.get("data") if extension else None
        if not isinstance(encoded, str) or len(encoded) > IMAGE_BYTES * 4 // 3 + 4:
            raise ValueError("Attach PNG, JPEG or WebP images of at most 2 MiB each.")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("An attached image is not valid base64.") from exc
        if not data or len(data) > IMAGE_BYTES:
            raise ValueError("Attach PNG, JPEG or WebP images of at most 2 MiB each.")
        artifact = f"user-{tag}-{index}"
        records.append((artifact, f"image-{index}.{extension}", encoded))
        metadata.append({"id": artifact, "name": f"image-{index}.{extension}", "bytes": len(data)})
    return records, metadata


def extract_artifacts(result, call_id):
    payload = tool_payload(result)
    if not isinstance(payload,dict) or not isinstance(payload.get("artifacts"),list):
        return result, []
    if len(payload["artifacts"]) > 4:
        raise ValueError("Too many tool artifacts.")
    records, metadata = [], []
    for index, artifact in enumerate(payload["artifacts"]):
        if not isinstance(artifact, dict):
            raise ValueError("Invalid artifact.")
        name = artifact.get("name","")
        encoded = artifact.get("base64","")
        limit = IMAGE_BYTES if isinstance(name, str) and IMAGE_NAME.fullmatch(name) else FILE_BYTES
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}",name) or not isinstance(encoded,str)
                or len(encoded) > limit * 4 // 3 + 4):
            raise ValueError("Invalid artifact name or size.")
        try:
            data=base64.b64decode(encoded,validate=True)
        except (ValueError,binascii.Error) as exc:
            raise ValueError("Invalid artifact encoding.") from exc
        if len(data) > limit:
            raise ValueError("Artifact exceeds its size limit (2 MiB for images, 64 KiB for other files).")
        key=f"{call_id}-{index}"
        records.append((key,name,encoded))
        metadata.append({"id":key,"name":name,"bytes":len(data)})
    return {**payload,"artifacts":metadata}, records
