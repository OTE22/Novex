"""Accept bounded inline artifacts returned by trusted external tools."""
import base64
import binascii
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
