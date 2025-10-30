import json
import os
import tempfile
import logging
from typing import Dict, Any

from openai import OpenAI
from app.core import settings


logger = logging.getLogger(__name__)


class LayoutExtractionError(Exception):
    pass


class LayoutExtractionService:
    def __init__(self, output_dir: str | None = None):
        if output_dir:
            self.output_dir = output_dir
        else:
            # Resolve to .../apps/backend/cv relative to this file, robust for container/host paths
            # this file: apps/backend/app/services/layout_service.py
            app_dir = os.path.dirname(os.path.dirname(__file__))  # apps/backend/app
            backend_dir = os.path.dirname(app_dir)                # apps/backend
            self.output_dir = os.path.join(backend_dir, "cv")
        os.makedirs(self.output_dir, exist_ok=True)

        api_key = os.getenv("OPENAI_API_KEY") or settings.LLM_API_KEY
        if not api_key:
            raise LayoutExtractionError("Missing OPENAI_API_KEY in environment")
        self._client = OpenAI(api_key=api_key)

        # Default model chosen for multimodal + JSON reliability
        self._model = os.getenv("OPENAI_LAYOUT_MODEL", "gpt-4o-mini")

    def _build_prompt(self) -> str:
        return (
            "You are a strict JSON generator for PDF CV page layout segmentation.\n"
            "Task: Analyze the attached PDF CV and return ONLY a JSON object (no prose) with this schema: \n"
            "{\n"
            "  \"pageWidth\": number,  // in points (pt), e.g., A4 is 595 x 842\n"
            "  \"pageHeight\": number,\n"
            "  \"pages\": [\n"
            "    {\n"
            "      \"pageNumber\": number,\n"
            "      \"sections\": [\n"
            "        {\n"
            "          \"id\": string,\n"
            "          \"bindingKey\": string,\n"
            "          \"type\": one of [block, list, header, image, rawHTML],\n"
            "          \"bbox\": [x, y, width, height],  // origin at bottom-left in points\n"
            "          \"style\": optional object (e.g., {\"fontSize\": number, \"fontWeight\": \"bold|normal\"})\n"
            "        }\n"
            "      ]\n"
            "    }\n"
            "  ]\n"
            "}\n"
            "Rules: \n"
            "- Use bbox as [x, y, width, height] with origin at bottom-left (PDF coords).\n"
            "- If you detect [x0, y0, x1, y1], convert to width=x1-x0 and height=y1-y0.\n"
            "- Provide meaningful bindingKey values like personalInfo, experience, education, skills, projects, etc.\n"
            "- Be concise but cover all visible sections.\n"
            "- Output must be valid JSON only."
        )

    def extract_layout_and_save(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        if not file_bytes:
            raise LayoutExtractionError("Empty file bytes provided")

        # Persist to a temp file so we can upload to OpenAI as a file
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
        logger.debug(f"[Layout] Temp PDF created: {tmp_path} ({len(file_bytes)} bytes)")

        try:
            # Upload file to OpenAI
            with open(tmp_path, "rb") as fh:
                uploaded = self._client.files.create(file=fh, purpose="assistants")
            logger.debug(f"[Layout] Uploaded file_id: {getattr(uploaded, 'id', None)}")

            prompt = self._build_prompt()

            # Use Responses API with input_file to let the model see the PDF
            response = self._client.responses.create(
                model=self._model,
                input=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": prompt},
                            {"type": "input_file", "file_id": uploaded.id},
                        ],
                    }
                ],
                temperature=0,
            )
            text = response.output_text if hasattr(response, "output_text") else ""
            logger.debug(f"[Layout] Response text length: {len(text)}")
            if len(text) > 0:
                logger.debug(f"[Layout] Response preview: {text[:500]}...")
            if not text:
                raise LayoutExtractionError("Empty response from OpenAI")

            try:
                data = json.loads(text)
            except Exception:
                # Attempt to strip code fences if present
                cleaned = text.strip()
                if cleaned.startswith("```"):
                    cleaned = cleaned.split("\n", 1)[1]
                    if cleaned.endswith("```"):
                        cleaned = cleaned[:-3]
                data = json.loads(cleaned)

            # Ensure required keys
            if not isinstance(data, dict) or "pages" not in data:
                raise LayoutExtractionError("Invalid JSON structure returned from model")

            # Save JSON to output dir
            base = os.path.splitext(os.path.basename(filename))[0] or "resume"
            out_path = os.path.join(self.output_dir, f"{base}.layout.json")
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            logger.info(f"[Layout] JSON saved: {out_path}")

            return {
                "outputPath": out_path,
                "layout": data,
            }
        except Exception as e:
            logger.error(f"Layout extraction error: {e}")
            raise LayoutExtractionError(str(e)) from e
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass


