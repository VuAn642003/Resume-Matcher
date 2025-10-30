import json
import logging
import os
from typing import Any, Dict, Optional

import httpx

from app.core.config import settings


logger = logging.getLogger(__name__)


class LayoutAnalysisService:
    """Thin adapter around the pdf-document-layout-analysis service.

    This calls the HTTP API exposed by the service running at settings.PDF_LAYOUT_ANALYZER_URL.
    It returns the parsed JSON layout when available.
    """

    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = (base_url or settings.PDF_LAYOUT_ANALYZER_URL).rstrip("/")
        logger.debug(f"LayoutAnalysisService initialized with base_url={self.base_url}")

    async def analyze_pdf_bytes(self, file_bytes: bytes, filename: str) -> Optional[Dict[str, Any]]:
        """Send PDF bytes to the analyzer and return JSON layout if possible.

        Returns None on any recoverable error to avoid blocking the primary upload flow.
        """
        try:
            form = {
                "parse_tables_and_math": str(
                    bool(settings.PDF_LAYOUT_PARSE_TABLES_AND_MATH)
                ).lower()
            }

            async with httpx.AsyncClient(timeout=90) as client:
                # The service accepts multipart form with the field name 'file'
                files = {"file": (filename or "resume.pdf", file_bytes, "application/pdf")}
                logger.info("Sending PDF to layout analyzer", extra={
                    "analyzer_url": self.base_url,
                    "filename": filename,
                })
                resp = await client.post(self.base_url, data=form, files=files)
                logger.info("Received response from layout analyzer", extra={
                    "status_code": resp.status_code,
                    "content_type": resp.headers.get("content-type"),
                })
                resp.raise_for_status()

            # Try JSON first; if not JSON, try to parse as text that contains JSON
            try:
                return resp.json()
            except Exception:
                text = resp.text
                try:
                    return json.loads(text)
                except Exception:
                    logger.warning("Layout analyzer returned non-JSON response; storing raw text")
                    return {"raw": text}
        except Exception as e:
            logger.warning(f"Layout analysis failed: {e}")
            return None


def get_resume_layout_storage_dir() -> str:
    """Directory to store layout JSON files keyed by resume_id."""
    # Place inside backend app directory to keep close to service
    base_dir = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir, "storage", "resume_layouts")
    path = os.path.abspath(base_dir)
    os.makedirs(path, exist_ok=True)
    return path

