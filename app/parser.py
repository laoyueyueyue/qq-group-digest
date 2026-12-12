"""向后兼容门面：真实实现已拆分至 app/parsers/{qq_faces,onebot_parser,qq_txt_parser}.py。"""

from app.parsers.onebot_parser import (
    URL_REGEX,
    extract_urls,
    parse_forward_nodes_to_text,
    parse_onebot_group_event,
)
from app.parsers.qq_faces import QQ_FACE_MAP, format_qq_face
from app.parsers.qq_txt_parser import parse_imported_text

__all__ = [
    "QQ_FACE_MAP",
    "URL_REGEX",
    "extract_urls",
    "format_qq_face",
    "parse_forward_nodes_to_text",
    "parse_imported_text",
    "parse_onebot_group_event",
]
