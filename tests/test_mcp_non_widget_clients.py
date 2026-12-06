"""#169: non-widget clients (Claude/Gemini web) get plain tools and analyze_video_url."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import drive_storage
import mcp_server as server
from job_queue import JobQueue
from mcp import types

URL = "https://example.test/video"


def client_info(name: str) -> types.Implementation:
    return types.Implementation(name=name, version="1")


class ClientDetectionTests(unittest.TestCase):
    def test_widget_and_non_widget_client_names(self):
        self.assertTrue(server._client_supports_widget(client_info("openai-mcp")))
        self.assertTrue(server._client_supports_widget(client_info("ChatGPT")))
        self.assertFalse(server._client_supports_widget(client_info("claude-ai")))
        self.assertFalse(server._client_supports_widget(client_info("Gemini")))
        self.assertFalse(server._client_supports_widget(client_info("some-cli")))
        # Missing clientInfo keeps the previous widget behavior.
        self.assertTrue(server._client_supports_widget(None))

    def _listed(self, name: str | None):
        info = client_info(name) if name is not None else None
        with patch.object(server, "_client_request_info", return_value=(None, info)):
            return asyncio.run(server._list_tools_for_client())

    def test_non_widget_listing_strips_widget_meta_and_adds_one_call_tool(self):
        tools = self._listed("claude-ai")
        names = {tool.name for tool in tools}
        self.assertIn("analyze_video_url", names)
        for tool in tools:
            meta = tool.meta or {}
            self.assertNotIn("openai/outputTemplate", meta, tool.name)
            self.assertNotIn("resourceUri", meta.get("ui") or {}, tool.name)
        prepare = next(tool for tool in tools if tool.name == "prepare_video_for_chatgpt")
        # ui held only resourceUri, so it is removed entirely; invocation strings stay.
        self.assertNotIn("ui", prepare.meta or {})
        self.assertIn("openai/toolInvocation/invoking", prepare.meta)
        analysis = next(tool for tool in tools if tool.name == "analyze_prepared_video")
        self.assertEqual(analysis.meta["ui"], {"visibility": ["model", "app"]})

    def test_widget_listing_matches_the_unwrapped_output(self):
        baseline = asyncio.run(server.mcp.list_tools())
        tools = self._listed("openai-mcp")
        self.assertNotIn("analyze_video_url", {tool.name for tool in tools})
        self.assertEqual(
            {tool.name: tool.model_dump() for tool in tools},
            {tool.name: tool.model_dump() for tool in baseline if tool.name != "analyze_video_url"},
        )

    def test_missing_client_info_is_identical_to_widget_listing(self):
        tools = self._listed(None)
        self.assertNotIn("analyze_video_url", {tool.name for tool in tools})
        meta = next(tool for tool in tools if tool.name == "prepare_video_for_chatgpt").meta
        self.assertEqual(meta["ui"], {"resourceUri": server.UI_URI})
        self.assertEqual(meta["openai/outputTemplate"], server.UI_URI)


class AnalyzeVideoUrlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.jobs = self.root / "mcp_jobs"
        self.queue = JobQueue(self.root / "queue", autostart=False)
        self.addCleanup(self.queue.close)
        patches = [patch.object(server, "MCP_ROOT", self.root),
                   patch.object(server, "MCP_JOBS_ROOT", self.jobs),
                   patch.object(server, "get_queue", return_value=self.queue),
                   patch.object(server, "validate_source_url", side_effect=lambda url: url),
                   patch.object(server, "MCP_MAX_SEGMENTS", 0),
                   patch.object(server, "storage_policy", return_value=MagicMock()),
                   patch.object(server, "report_progress"),
                   patch.dict(os.environ, {"MINIMAX_BASE_URL": "https://api.minimax.io/v1",
                                           "MINIMAX_MODEL": "fixture-model"})]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.job_id = server.pipeline.job_key(URL, "mcp-video-v1:120:None")

    def _mark_failed(self, operation_id: str, error: str = "fixture failure"):
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET status='failed',error=? WHERE id=?",
                       (error, operation_id))

    def _operations(self, operation: str | None = None) -> list[dict]:
        sql = "SELECT id,operation,status,inputs FROM jobs"
        args = ()
        if operation is not None:
            sql += " WHERE operation=?"
            args = (operation,)
        with self.queue.connect() as db:
            rows = db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def _prepare_job(self, analysis: dict | None = None):
        job = self.jobs / self.job_id
        (job / "segments").mkdir(parents=True)
        (job / "previews").mkdir(parents=True, exist_ok=True)
        (job / "source.mp4").write_bytes(b"original source")
        (job / "segments" / "segment_000.mp4").write_bytes(b"0123456789")
        manifest = {"version": 2, "status": "ready", "job_id": self.job_id,
                    "source": {"title": "fixture", "url": URL, "duration_seconds": 10,
                               "fingerprint": server.pipeline.file_fingerprint(job / "source.mp4")},
                    "segment_seconds": 120, "max_segments": None,
                    "segments": [{"index": 0, "filename": "segment_000.mp4", "start_seconds": 0,
                                  "end_seconds": 10, "size_bytes": 10, "mime_type": "video/mp4"}]}
        (job / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if analysis is not None:
            (job / "analysis").mkdir()
            (job / "analysis" / "result.json").write_text(json.dumps(analysis), encoding="utf-8")
        return job, manifest

    def test_unprepared_url_submits_prepare_then_reports_running(self):
        result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["job_id"], self.job_id)
        self.assertEqual(result["operation"], "prepare")
        self.assertIn("analyze_video_url", result["next_step"])
        self.assertIn("Do not summarize", result["next_step"])
        # Gemini caps tool calls per turn; it must be told to stop and report progress, not guess.
        self.assertIn("cannot make another tool call", result["next_step"])
        prepares = self._operations("prepare")
        self.assertEqual(len(prepares), 1)
        inputs = json.loads(prepares[0]["inputs"])
        self.assertEqual(inputs, {"url": URL, "segment_seconds": 120, "max_segments": None})

    def test_prepared_without_analysis_submits_analyze_only_when_opted_out(self):
        self._prepare_job()
        result = asyncio.run(server.analyze_video_url(URL, upload_drive=False, wait_seconds=0))
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["operation"], "analyze")
        self.assertEqual([row["operation"] for row in self._operations()], ["analyze"])
        with patch.object(drive_storage, "configured", return_value=True):
            result = asyncio.run(server.analyze_video_url(URL, upload_drive=False, wait_seconds=0))
        self.assertEqual(result["status"], "running")
        self.assertEqual([row["operation"] for row in self._operations()], ["analyze"])

    def test_prepared_without_analysis_queues_drive_when_configured(self):
        self._prepare_job()
        with patch.object(drive_storage, "configured", return_value=True):
            result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "running")
        self.assertEqual(sorted(row["operation"] for row in self._operations()),
                         ["analyze", "drive"])

    def test_existing_analysis_returns_complete_without_new_operations(self):
        job, manifest = self._prepare_job()
        (job / "analysis").mkdir()
        analysis = {"status": "complete",
                    "cache_signature": server.analysis_cache_signature(job / "source.mp4", manifest),
                    "timeline": [], "audio_status": "complete"}
        (job / "analysis" / "result.json").write_text(json.dumps(analysis), encoding="utf-8")
        result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["job_id"], self.job_id)
        self.assertEqual(result["analysis"]["status"], "complete")
        self.assertIn("transcript", result["next_step"])
        self.assertEqual(self._operations(), [])

    def test_failed_prepare_returns_error_fields_and_never_resubmits(self):
        operation = self.queue.submit("prepare", {
            "url": URL, "segment_seconds": 120, "max_segments": None}, self.job_id)
        self._mark_failed(operation["operation_id"], "video unavailable")
        result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "VIDEO_UNAVAILABLE")
        self.assertIn("user_message", result)
        self.assertIn("next_steps", result)
        self.assertEqual(len(self._operations("prepare")), 1)

    def test_failed_analyze_returns_error_and_never_resubmits(self):
        self._prepare_job()
        operation = self.queue.submit("analyze", {"job_id": self.job_id}, self.job_id)
        self._mark_failed(operation["operation_id"], "minimax exploded")
        result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "ANALYSIS_FAILED")
        self.assertIn("minimax exploded", result["error"])
        self.assertEqual(len(self._operations("analyze")), 1)

    def test_wait_seconds_is_clamped_between_zero_and_110(self):
        # Patching the module reference keeps asyncio's event loop on the real clock.
        def fake_time(ticks):
            clock = MagicMock()
            clock.monotonic.side_effect = ticks
            return clock
        waiting_step = lambda *args: {
            "kind": "waiting", "operation": {
                "operation_id": "f" * 32, "operation": "prepare",
                "status": "running", "progress": {"stage": "download"}}}
        with patch.object(server, "_analyze_video_url_step", side_effect=waiting_step) as step, \
             patch.object(server, "time", fake_time([0.0, 40.0, 80.0, 120.0])), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            result = asyncio.run(server.analyze_video_url(URL, wait_seconds=0))
        self.assertEqual(result["status"], "running")
        self.assertEqual(step.call_count, 1)

        with patch.object(server, "_analyze_video_url_step", side_effect=waiting_step) as step, \
             patch.object(server, "time", fake_time([0.0, 40.0, 80.0, 120.0, 160.0, 200.0])), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            result = asyncio.run(server.analyze_video_url(URL, wait_seconds=200))
        self.assertEqual(result["status"], "running")
        # 200 is clamped to 110: iterations at t=40, 80, 120 stop once past 110.
        self.assertEqual(step.call_count, 3)


if __name__ == "__main__":
    unittest.main()
