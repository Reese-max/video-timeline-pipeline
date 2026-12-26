"""Server-side analysis start fallback, analysis_state reporting and tool call logs."""
import asyncio
import builtins
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stdout
from unittest.mock import patch

import mcp_server as server
from job_queue import JobQueue, JobBusyError


class FallbackCase(unittest.TestCase):
    DELAY = 120

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.jobs = self.root / 'mcp_jobs'
        self.job_id = '0123456789ab'
        self.job = self.jobs / self.job_id
        (self.job / 'segments').mkdir(parents=True)
        (self.job / 'source.mp4').write_bytes(b'original source')
        (self.job / 'segments' / 'segment_000.mp4').write_bytes(b'0123456789')
        self.manifest = {'version': 2, 'status': 'ready', 'job_id': self.job_id,
                         'source': {'title': 'fixture', 'url': 'https://example.com/video',
                                    'duration_seconds': 10},
                         'segment_seconds': 15, 'max_segments': None, 'segments': [
                             {'index': 0, 'filename': 'segment_000.mp4', 'start_seconds': 0,
                              'end_seconds': 10, 'size_bytes': 10, 'mime_type': 'video/mp4'}]}
        (self.job / 'manifest.json').write_text(json.dumps(self.manifest), encoding='utf-8')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.temp.cleanup)
        for p in (patch.object(server, 'MCP_ROOT', self.root),
                  patch.object(server, 'MCP_JOBS_ROOT', self.jobs),
                  patch.object(server, 'MCP_MIN_FREE_BYTES', 0),
                  patch.object(server, 'MCP_ANALYSIS_FALLBACK_SECONDS', self.DELAY),
                  patch.dict(os.environ, {'MINIMAX_MODEL': 'fixture-model',
                                          'MINIMAX_BASE_URL': 'https://api.minimax.io/v1'}),
                  patch.object(server.drive_storage, 'configured', return_value=False),
                  patch.dict(server._SYNC_PREPARED_AT, clear=True)):
            self.stack.enter_context(p)

    def fresh_queue(self, name='queue'):
        queue = JobQueue(self.root / name, autostart=False)
        self.addCleanup(queue.close)
        return queue

    def make_job(self, job_id):
        """Create a prepared job directory with manifest and media for another id."""
        job = self.jobs / job_id
        (job / 'segments').mkdir(parents=True)
        (job / 'source.mp4').write_bytes(b'original source')
        (job / 'segments' / 'segment_000.mp4').write_bytes(b'0123456789')
        manifest = {**self.manifest, 'job_id': job_id}
        (job / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return manifest

    def complete_prepare(self, queue, age=130, job_id=None, manifest=None):
        """Insert a completed prepare record aged `age` seconds."""
        job_id = job_id or self.job_id
        operation = queue.submit('prepare', {'url': 'https://example.com/video'}, job_id)
        with queue.connect() as db:
            db.execute("UPDATE jobs SET status='completed', updated=?, result=? WHERE id=?",
                       (time.time() - age,
                        json.dumps(server.tool_payload(manifest or self.manifest)),
                        operation['operation_id']))
        return operation['operation_id']

    def records(self, queue, operation, job_id=None):
        with queue.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM jobs WHERE job_id=? AND operation=?",
                (job_id or self.job_id, operation))]

    def rescan(self, queue):
        """Undo the scan throttle so the next idle call really scans."""
        queue._analysis_fallback_scan_at = 0.0
        server.analysis_fallback_idle(queue)


class AnalysisStartFallbackTests(FallbackCase):
    def test_completed_prepare_queues_analyze_and_drive_once(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server.drive_storage, 'configured', return_value=True):
            for _ in range(3):
                self.rescan(queue)
        analyze = self.records(queue, 'analyze')
        drive = self.records(queue, 'drive')
        self.assertEqual(len(analyze), 1)
        self.assertEqual(json.loads(analyze[0]['inputs']), {'job_id': self.job_id})
        self.assertEqual(len(drive), 1)
        self.assertEqual(json.loads(drive[0]['inputs']), {'job_id': self.job_id})
        self.assertIn(self.job_id, queue._analysis_fallback_handled)

    def test_disabled_never_queues(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server, 'MCP_ANALYSIS_FALLBACK_SECONDS', 0):
            self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])

    def test_too_fresh_and_too_old_prepares_are_skipped(self):
        queue = self.fresh_queue()
        for job_id, age in (('aaaa00000001', self.DELAY - 10),
                            ('aaaa00000002', self.DELAY + server.ANALYSIS_FALLBACK_WINDOW_SECONDS + 10)):
            manifest = self.make_job(job_id)
            self.complete_prepare(queue, age=age, job_id=job_id, manifest=manifest)
            self.rescan(queue)
            self.assertEqual(self.records(queue, 'analyze', job_id), [])
            self.assertNotIn(job_id, getattr(queue, '_analysis_fallback_handled', set()))

    def test_existing_analyze_records_skip_fallback(self):
        for index, status in enumerate(('completed', 'cancelled', 'queued')):
            with self.subTest(status=status):
                queue = self.fresh_queue(f'queue-{index}')
                self.complete_prepare(queue)
                submitted = queue.submit('analyze', {'job_id': self.job_id}, self.job_id)
                if status != 'queued':
                    with queue.connect() as db:
                        db.execute("UPDATE jobs SET status=? WHERE id=?",
                                   (status, submitted['operation_id']))
                self.rescan(queue)
                self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_saved_analysis_files_skip_fallback_without_hashing(self):
        # Even a stale or partial result means a run already started once.
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        (self.job / 'analysis').mkdir()
        (self.job / 'analysis' / 'result.json').write_text(
            json.dumps({'status': 'partial', 'cache_signature': 'stale'}), encoding='utf-8')
        with patch.object(server.pipeline, 'file_sha256') as hashed, \
                patch.object(server, 'read_manifest', side_effect=server.read_manifest) as read:
            for _ in range(3):
                self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])
        hashed.assert_not_called()  # The scheduler thread must not hash the source.
        self.assertEqual(read.call_count, 1)  # Decided once, not re-read on every scan.

    def test_synchronous_work_on_the_job_defers_fallback(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        queue.slots.acquire(self.job_id)  # What run_job holds while a synchronous analysis runs.
        self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])
        self.assertNotIn(self.job_id, queue._analysis_fallback_handled)
        queue.slots.release(self.job_id)
        self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_running_queue_unit_does_not_delay_fallback(self):
        # A Drive unit already running for the job pairs with the analysis instead of blocking it.
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        drive = queue.submit('drive', {'job_id': self.job_id}, self.job_id)
        with queue.connect() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (drive['operation_id'],))
        queue.slots.acquire(self.job_id)
        with patch.object(server.drive_storage, 'configured', return_value=True):
            self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)
        self.assertEqual(len(self.records(queue, 'drive')), 1)

    def test_fallback_decides_under_the_admission_lock(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        real, admitted = server.prepared_media_path, []

        def during_decision(job_dir, manifest):
            # run_job admits synchronous work only when it can take this lock.
            admitted.append(queue.execution_lock.acquire(blocking=False))
            return real(job_dir, manifest)

        with patch.object(server, 'prepared_media_path', side_effect=during_decision):
            self.rescan(queue)
        self.assertEqual(admitted, [False])
        self.assertEqual(len(self.records(queue, 'analyze')), 1)
        self.assertTrue(queue.execution_lock.acquire(blocking=False))  # Released afterwards.
        queue.execution_lock.release()

    def test_busy_admission_lock_defers_fallback(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with queue.execution_lock:
            self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])
        self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_idle_duties_are_isolated(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server, 'report_queue_idle', side_effect=RuntimeError('fixture failure')), \
                self.assertLogs(server.__name__, level='ERROR'):
            server.queue_idle(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_missing_media_and_manifest_skip_fallback(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        (self.job / 'segments' / 'segment_000.mp4').unlink()
        self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])

    def test_existing_drive_record_still_allows_analyze(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        queue.submit('drive', {'job_id': self.job_id}, self.job_id)
        with patch.object(server.drive_storage, 'configured', return_value=True):
            self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)
        self.assertEqual(len(self.records(queue, 'drive')), 1)

    def test_completed_drive_backup_still_allows_analyze_only(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server.drive_storage, 'configured', return_value=True), \
                patch.object(server, 'completed_drive_state', return_value={'status': 'drive_ready'}):
            self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)
        self.assertEqual(self.records(queue, 'drive'), [])

    def test_sync_prepare_registration_queues_after_delay(self):
        queue = self.fresh_queue()
        with patch.object(server, 'prepare_video_locked', return_value=self.manifest):
            result = asyncio.run(server.prepare_video_for_chatgpt('https://example.com/video'))
        self.assertFalse(result.isError)
        self.assertIn(self.job_id, server._SYNC_PREPARED_AT)
        # Not yet past the delay: nothing is queued.
        self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])
        # Aged past the delay: the fallback queues analysis for the sync-prepared job.
        server._SYNC_PREPARED_AT[self.job_id] = time.time() - self.DELAY - 5
        self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_sync_upload_prepare_also_registers(self):
        self.fresh_queue()
        reference = {'file_id': 'file-upload', 'download_url': 'https://files.oaiusercontent.com/x.mp4',
                     'mime_type': 'video/mp4', 'file_name': 'fixture.mp4'}
        with patch.object(server, 'run_job', return_value=self.manifest):
            result = asyncio.run(server.prepare_uploaded_video(reference))
        self.assertFalse(result.isError)
        self.assertIn(self.job_id, server._SYNC_PREPARED_AT)

    def test_registration_disabled_skips_memory_entry(self):
        self.fresh_queue()
        with patch.object(server, 'MCP_ANALYSIS_FALLBACK_SECONDS', 0), \
                patch.object(server, 'prepare_video_locked', return_value=self.manifest):
            result = asyncio.run(server.prepare_video_for_chatgpt('https://example.com/video'))
        self.assertFalse(result.isError)
        self.assertNotIn(self.job_id, server._SYNC_PREPARED_AT)

    def test_job_busy_is_retried_next_scan(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(queue, 'submit', side_effect=JobBusyError('draining')):
            server.analysis_fallback_idle(queue)
        self.assertNotIn(self.job_id, getattr(queue, '_analysis_fallback_handled', set()))
        self.assertEqual(self.records(queue, 'analyze'), [])
        self.rescan(queue)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)

    def test_other_submit_failure_is_not_retried(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(queue, 'submit', side_effect=RuntimeError('fixture failure')):
            server.analysis_fallback_idle(queue)
        self.assertIn(self.job_id, queue._analysis_fallback_handled)
        self.rescan(queue)
        self.assertEqual(self.records(queue, 'analyze'), [])

    def test_record_query_failure_is_not_retried(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        real, calls = queue.connect, []

        def failing_job_query():
            calls.append(1)
            if len(calls) == 2:  # The first connect lists candidates, the second reads this job's records.
                raise RuntimeError('fixture failure')
            return real()

        with patch.object(queue, 'connect', side_effect=failing_job_query), redirect_stdout(io.StringIO()):
            self.rescan(queue)
            self.rescan(queue)
        self.assertEqual(len(calls), 3)  # The second scan only lists candidates.
        self.assertEqual(self.records(queue, 'analyze'), [])

    def test_one_job_failure_does_not_block_another(self):
        queue = self.fresh_queue()
        other_id = 'fedcba987654'
        manifest = self.make_job(other_id)
        self.complete_prepare(queue, job_id=self.job_id)
        self.complete_prepare(queue, job_id=other_id, manifest=manifest)
        real_submit = queue.submit
        def fail_first(operation, inputs, job_id=None):
            if job_id == self.job_id:
                raise RuntimeError('fixture failure')
            return real_submit(operation, inputs, job_id)
        with patch.object(queue, 'submit', side_effect=fail_first):
            server.analysis_fallback_idle(queue)
        self.assertIn(self.job_id, queue._analysis_fallback_handled)
        self.assertEqual(len(self.records(queue, 'analyze', other_id)), 1)


class AnalysisStateTests(FallbackCase):
    def prepared_state(self, queue):
        with patch.object(server, 'get_queue', return_value=queue):
            snapshot = asyncio.run(server.get_prepared_video(self.job_id))
        return snapshot

    def test_not_started_reports_auto_start_countdown(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue, age=10)
        snapshot = self.prepared_state(queue)
        state = snapshot['analysis_state']
        self.assertEqual(state['state'], 'not_started')
        self.assertIsInstance(state['auto_start_in_seconds'], int)
        self.assertGreaterEqual(state['auto_start_in_seconds'], 0)
        self.assertIsNone(state['operation_id'])

    def test_state_read_while_the_fallback_decides_still_reports_the_countdown(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        real, seen = server.prepared_media_path, []

        def during_decision(job_dir, manifest):
            if not seen:  # A status read that lands between the fallback's checks and its submit.
                with patch.object(server, 'get_queue', return_value=queue):
                    seen.append(server.analysis_start_state(self.job_id, None))
            return real(job_dir, manifest)

        with patch.object(server, 'prepared_media_path', side_effect=during_decision):
            self.rescan(queue)
        self.assertEqual(seen[0]['state'], 'not_started')
        self.assertEqual(seen[0]['auto_start_in_seconds'], 0)
        self.assertEqual(len(self.records(queue, 'analyze')), 1)
        self.assertIn(self.job_id, queue._analysis_fallback_handled)

    def test_not_started_disabled_tells_model_to_call_analyze(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server, 'MCP_ANALYSIS_FALLBACK_SECONDS', 0):
            snapshot = self.prepared_state(queue)
        state = snapshot['analysis_state']
        self.assertEqual(state['state'], 'not_started')
        self.assertIsNone(state['auto_start_in_seconds'])
        self.assertTrue(any('analyze_prepared_video' in step for step in state['next_steps']))

    def test_queued_and_failed_report_operation_id(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        submitted = queue.submit('analyze', {'job_id': self.job_id}, self.job_id)
        state = self.prepared_state(queue)['analysis_state']
        self.assertEqual(state['state'], 'queued')
        self.assertEqual(state['operation_id'], submitted['operation_id'])
        with queue.connect() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (submitted['operation_id'],))
        state = self.prepared_state(queue)['analysis_state']
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['operation_id'], submitted['operation_id'])
        self.assertTrue(any('resume_video_job' in step for step in state['next_steps']))

    def test_running_synchronous_analysis_reports_running(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        with patch.object(server, '_SYNC_ANALYZING', {self.job_id}):
            state = self.prepared_state(queue)['analysis_state']
        self.assertEqual(state['state'], 'running')
        self.assertIsNone(state['operation_id'])
        self.assertIsNone(state['auto_start_in_seconds'])

    def test_synchronous_analysis_is_marked_only_while_it_runs(self):
        seen = []

        def running(job_id):
            seen.append(job_id in server._SYNC_ANALYZING)
            raise RuntimeError('fixture failure')

        with patch.object(server, 'analyze_prepared_sync', side_effect=running), \
                self.assertRaises(RuntimeError):
            server.analyze_prepared_inline(self.job_id)
        self.assertEqual(seen, [True])
        self.assertNotIn(self.job_id, server._SYNC_ANALYZING)

    def test_saved_analysis_files_disable_countdown(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue, age=10)
        (self.job / 'analysis').mkdir()
        (self.job / 'analysis' / 'result.json').write_text(
            json.dumps({'status': 'partial', 'cache_signature': 'stale'}), encoding='utf-8')
        snapshot = self.prepared_state(queue)
        self.assertIsNone(snapshot['analysis'])
        state = snapshot['analysis_state']
        self.assertEqual(state['state'], 'not_started')
        self.assertIsNone(state['auto_start_in_seconds'])
        self.assertTrue(any('使用者同意後' in step and 'analyze_prepared_video' in step
                            for step in state['next_steps']))

    def test_finished_record_without_usable_result_asks_the_user_first(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue, age=10)
        submitted = queue.submit('analyze', {'job_id': self.job_id}, self.job_id)
        with queue.connect() as db:
            db.execute("UPDATE jobs SET status='completed', result=? WHERE id=?",
                       (json.dumps({'status': 'partial'}), submitted['operation_id']))
        snapshot = self.prepared_state(queue)
        self.assertTrue(snapshot['analysis_invalidated'])
        state = snapshot['analysis_state']
        self.assertEqual(state['state'], 'not_started')
        self.assertIsNone(state['auto_start_in_seconds'])
        self.assertTrue(any('使用者同意後' in step and 'analyze_prepared_video' in step
                            for step in state['next_steps']))

    def test_needs_review_analysis_is_not_presented_as_complete_evidence(self):
        ready = server.analysis_start_state(self.job_id, {'quality': {'status': 'evidence_available'}})
        review = server.analysis_start_state(
            self.job_id, {'status': 'partial', 'quality': {'status': 'needs_review'}})
        self.assertEqual((ready['state'], review['state']), ('completed', 'completed'))
        self.assertIn('可依逐字稿', ready['user_message'])
        self.assertNotIn('可依逐字稿', review['user_message'])
        self.assertTrue(any('needs_review' in step for step in review['next_steps']))

    def test_completed_analysis_reports_completed(self):
        queue = self.fresh_queue()
        self.complete_prepare(queue)
        result_path = self.job / 'analysis' / 'result.json'
        result_path.parent.mkdir()
        result = {'status': 'partial',
                  'cache_signature': server.analysis_cache_signature(self.job / 'source.mp4', self.manifest)}
        result_path.write_text(json.dumps(result), encoding='utf-8')
        snapshot = self.prepared_state(queue)
        self.assertIsNotNone(snapshot['analysis'])
        self.assertEqual(snapshot['analysis_state']['state'], 'completed')
        self.assertIsNone(snapshot['analysis_state']['operation_id'])
        # The stored result has no usable evidence, so the saved quality check drives the message.
        self.assertEqual(snapshot['analysis']['quality']['status'], 'needs_review')
        self.assertIn('覆核', snapshot['analysis_state']['user_message'])

    def test_expired_media_snapshot_has_no_analysis_state(self):
        queue = self.fresh_queue()
        (self.job / 'source.mp4').unlink()
        (self.job / 'segments' / 'segment_000.mp4').unlink()
        snapshot = self.prepared_state(queue)
        self.assertEqual(snapshot['error_code'], 'MEDIA_EXPIRED')
        self.assertNotIn('analysis_state', snapshot)

    def test_completed_prepare_operation_reports_analysis_state(self):
        queue = self.fresh_queue()
        operation_id = self.complete_prepare(queue)
        with patch.object(server, 'get_queue', return_value=queue):
            refreshed = asyncio.run(server.get_video_job(operation_id))
        self.assertEqual(refreshed['status'], 'completed')
        self.assertEqual(refreshed['analysis_state']['state'], 'not_started')
        self.assertIsInstance(refreshed['analysis_state']['auto_start_in_seconds'], int)

    def test_expired_prepare_operation_has_no_analysis_state(self):
        queue = self.fresh_queue()
        operation_id = self.complete_prepare(queue, age=10)
        (self.job / 'segments' / 'segment_000.mp4').unlink()
        with patch.object(server, 'get_queue', return_value=queue):
            refreshed = asyncio.run(server.get_video_job(operation_id))
        self.assertEqual(refreshed['status'], 'expired')
        self.assertNotIn('analysis_state', refreshed)

    def test_other_operations_have_no_analysis_state(self):
        queue = self.fresh_queue()
        submitted = queue.submit('analyze', {'job_id': self.job_id}, self.job_id)
        with patch.object(server, 'get_queue', return_value=queue):
            refreshed = asyncio.run(server.get_video_job(submitted['operation_id']))
        self.assertNotIn('analysis_state', refreshed)


class ToolCallLogTests(FallbackCase):
    def call_log(self, name, arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            result = asyncio.run(server.mcp.call_tool(name, arguments))
        return result, output.getvalue()

    def tool_lines(self, text):
        return [line for line in text.splitlines() if line.startswith('[tool]')]

    def test_tool_call_logs_one_line_with_ids(self):
        queue = self.fresh_queue()
        operation = queue.submit('prepare', {'url': 'https://example.com/video'}, self.job_id)
        with patch.object(server, 'get_queue', return_value=queue):
            _, log = self.call_log('cancel_video_job', {'operation_id': operation['operation_id']})
        lines = self.tool_lines(log)
        self.assertEqual(len(lines), 1)
        self.assertIn(f"name=cancel_video_job", lines[0])
        self.assertIn(f"operation_id={operation['operation_id']}", lines[0])
        self.assertIn(f'job_id={self.job_id}', lines[0])  # From the result's structured content.
        self.assertIn('outcome=ok', lines[0])
        self.assertRegex(lines[0], r'ms=\d+$')

    def test_tool_call_never_logs_url_arguments(self):
        url = 'https://example.com/sensitive-video'
        with patch.object(server, 'validate_source_url', side_effect=lambda value: value), \
                patch.object(server.pipeline, 'probe_video_source', return_value={'status': 'ok'}):
            _, log = self.call_log('probe_video_source', {'url': url})
        lines = self.tool_lines(log)
        self.assertEqual(len(lines), 1)
        self.assertIn('name=probe_video_source', lines[0])
        self.assertNotIn(url, log)
        self.assertNotIn('sensitive-video', log)
        self.assertIn('job_id=-', lines[0])
        self.assertIn('operation_id=-', lines[0])

    def test_tool_call_log_picks_job_id_from_structured_result(self):
        self.fresh_queue()
        with patch.object(server, 'prepare_video_locked', return_value=self.manifest):
            _, log = self.call_log('prepare_video_for_chatgpt', {'url': 'https://example.com/video'})
        lines = self.tool_lines(log)
        self.assertEqual(len(lines), 1)
        self.assertIn(f'job_id={self.job_id}', lines[0])
        self.assertNotIn('example.com', lines[0])

    def test_tool_error_logs_error_and_reraises(self):
        queue = self.fresh_queue()
        unknown = 'f' * 32
        with patch.object(server, 'get_queue', return_value=queue), \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(Exception):
            asyncio.run(server.mcp.call_tool('get_video_job', {'operation_id': unknown}))
        lines = self.tool_lines(output.getvalue())
        self.assertEqual(len(lines), 1)
        self.assertIn('name=get_video_job', lines[0])
        self.assertIn(f'operation_id={unknown}', lines[0])
        self.assertIn('outcome=error', lines[0])

    def test_cancelled_call_still_logs_one_line(self):
        with patch.object(server.FastMCP, 'call_tool', side_effect=asyncio.CancelledError()), \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(asyncio.CancelledError):
            asyncio.run(server.mcp.call_tool('get_video_job', {'operation_id': 'ab' * 16}))
        lines = self.tool_lines(output.getvalue())
        self.assertEqual(len(lines), 1)
        self.assertIn('outcome=error', lines[0])

    def test_broken_log_stream_does_not_change_the_call_outcome(self):
        queue = self.fresh_queue()
        operation = queue.submit('prepare', {'url': 'https://example.com/video'}, self.job_id)
        real_print = builtins.print

        def broken(*args, **kwargs):
            if args and str(args[0]).startswith('[tool]'):
                raise OSError('log stream closed')
            return real_print(*args, **kwargs)

        with patch.object(server, 'get_queue', return_value=queue), patch.object(builtins, 'print', broken):
            asyncio.run(server.mcp.call_tool('cancel_video_job', {'operation_id': operation['operation_id']}))
            with self.assertRaises(Exception) as raised:
                asyncio.run(server.mcp.call_tool('get_video_job', {'operation_id': 'f' * 32}))
        self.assertEqual(self.records(queue, 'prepare')[0]['status'], 'cancelled')
        self.assertNotIsInstance(raised.exception, OSError)  # The tool's own error still surfaces.

    def test_non_id_arguments_are_not_logged(self):
        queue = self.fresh_queue()
        with patch.object(server, 'get_queue', return_value=queue), \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(Exception):
            asyncio.run(server.mcp.call_tool('cancel_video_job', {'operation_id': 'not-an-id'}))
        lines = self.tool_lines(output.getvalue())
        self.assertEqual(len(lines), 1)
        self.assertIn('operation_id=-', lines[0])
        self.assertNotIn('not-an-id', lines[0])
        self.assertIn('outcome=error', lines[0])

    def test_crafted_tool_name_is_not_logged(self):
        name = 'x\n[tool] name=forged job_id=- operation_id=- outcome=ok ms=0'
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(Exception):
            asyncio.run(server.mcp.call_tool(name, {}))
        lines = self.tool_lines(output.getvalue())
        self.assertEqual(len(lines), 1)
        self.assertIn('name=- ', lines[0])
        self.assertNotIn('forged', output.getvalue())


class ModelFacingTextTests(unittest.TestCase):
    def test_fallback_note_states_seconds_not_the_variable_name(self):
        tools = asyncio.run(server.mcp.list_tools())
        texts = [server.mcp.instructions or ''] + [tool.description or '' for tool in tools]
        self.assertEqual([text for text in texts if 'MCP_ANALYSIS_FALLBACK_SECONDS' in text], [])
        self.assertIn(server.ANALYSIS_FALLBACK_NOTE, server.mcp.instructions)
        if server.MCP_ANALYSIS_FALLBACK_SECONDS > 0:
            self.assertIn(f'about {server.MCP_ANALYSIS_FALLBACK_SECONDS} seconds', server.ANALYSIS_FALLBACK_NOTE)
        else:
            self.assertEqual(server.ANALYSIS_FALLBACK_NOTE, '')


if __name__ == '__main__':
    unittest.main()
