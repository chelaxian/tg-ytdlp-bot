"""send_videos: when the downloaded file disappears mid-send and Telegram answers
"Failed to decode", the user must get an explicit error, not silence.

Observed on DE 05.12.2026 01:05:24 UTC (LOG_EXCEPTION path, journal): a 555 MiB
download was being uploaded; the thumbnail was gone (Errno 2), the document
fallback was attempted, Telegram answered "Failed to decode" and the video file
was no longer on disk. The "else branch" of send_videos (the non-caption path)
returned None with reason=file_vanished_failed_to_decode WITHOUT calling
send_error_to_user, while the two sibling branches (main loop / minimal caption)
do send VIDEO_FILE_NOT_FOUND_MSG. The user got nothing.

The test executes the REAL DOWN_AND_UP.sender.send_videos with stubbed
neighbours (no Telegram, network or CONFIG); fails before the fix.
"""
import os
import sys
import types
import unittest
import importlib
from unittest import mock


def _mod(name, attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _install_stubs():
    stubs = {
        'pyrogram': _mod('pyrogram', {'enums': types.SimpleNamespace(
            ParseMode=types.SimpleNamespace(HTML='html'),
            ChatType=types.SimpleNamespace(PRIVATE='private'))}),
        'pyrogram.errors': _mod('pyrogram.errors', {
            'FloodWait': type('FloodWait', (Exception,), {}),
            'UserIsBlocked': type('UserIsBlocked', (Exception,), {})}),
        'pyrogram.types': _mod('pyrogram.types', {
            'ReplyParameters': lambda **k: k, 'InputPaidMediaVideo': object}),
        'HELPERS.app_instance': {'get_app': lambda: None},
        'HELPERS.logger': {'logger': mock.MagicMock(), 'get_log_channel': lambda *a, **k: None,
                           'send_error_to_user': mock.MagicMock(),
                           'log_error_to_channel': mock.MagicMock()},
        'HELPERS.download_status': {'progress_bar': lambda *a, **k: None},
        'HELPERS.limitter': {'TimeFormatter': lambda ms: '0s', 'humanbytes': lambda n: '0B',
                             'should_apply_limits_to_admin': lambda **k: True},
        'HELPERS.caption': {'truncate_caption': lambda **kw: (kw.get('title', ''), '', '', kw.get('tags_text', ''), '', False)},
        'DOWN_AND_UP.ffmpeg': {'get_video_info_ffprobe': lambda *a, **k: (0, 0, 0)},
        'HELPERS.safe_messeger': {'safe_forward_messages': lambda *a, **k: None,
                                  'safe_send_message': mock.MagicMock(),
                                  'safe_edit_message_text': lambda *a, **k: None,
                                  'read_flood_wait_remaining': lambda uid: (0, ''),
                                  '_write_flood_wait_file': lambda *a, **k: None},
        'URL_PARSERS.thumbnail_downloader': {'download_thumbnail': lambda *a, **k: None},
        'CONFIG.config': {'Config': types.SimpleNamespace(STAR_RECEIVER=0)},
        'CONFIG.messages': {'Messages': object, 'safe_get_messages': lambda uid: mock.MagicMock()},
        'CONFIG.limits': {'LimitsConfig': types.SimpleNamespace(NSFW_STAR_COST=0)},
        'HELPERS.upload_guard': {'timed_upload': lambda fn, timeout=None, dedup_key=None: fn(),
                                 'UploadAlreadyInProgressError': type('UploadAlreadyInProgressError', (Exception,), {})},
        'HELPERS.filesystem_hlp': {'sanitize_filename': lambda s: s},
        'HELPERS.frame_grab': {'grab_representative_frame': lambda *a, **k: None},
    }
    for k, v in stubs.items():
        stub_mod = v if isinstance(v, types.ModuleType) else _mod(k, v)
        sys.modules[k] = stub_mod
        if '.' in k:
            # ``from pkg.sub import name`` first looks the submodule up as an
            # attribute of the already-imported parent package: bind it there too.
            parent_name, attr = k.rsplit('.', 1)
            parent = sys.modules.get(parent_name)
            if parent is None:
                try:
                    parent = importlib.import_module(parent_name)
                except Exception:
                    parent = _mod(parent_name, {'__path__': []})
                    sys.modules[parent_name] = parent
            setattr(parent, attr, stub_mod)
    return stubs


class SendVideosFileVanishedFailedToDecode(unittest.TestCase):
    def setUp(self):
        self.tmp = self._mk_tmp()
        self.video = os.path.join(self.tmp, 'clip.mp4')
        with open(self.video, 'wb') as f:
            f.write(b'0' * 4096)
        self.thumb = os.path.join(self.tmp, 'clip.__tgthumb_ext.jpg')  # never created -> Errno 2
        self.stubs = _install_stubs()
        sys.modules.pop('DOWN_AND_UP.sender', None)
        import DOWN_AND_UP.sender as sender
        self.sender = sender
        sender.app = mock.MagicMock()
        self.message = types.SimpleNamespace(
            chat=types.SimpleNamespace(type='private', id=42), id=1, text='', reply=mock.MagicMock())

    @staticmethod
    def _mk_tmp():
        import tempfile
        return tempfile.mkdtemp(prefix='tv_')

    def _run(self, delete_on_decode):
        """send_video -> thumbnail Errno 2 -> document fallback -> 'Failed to decode'."""
        s = self.sender
        real_exists = os.path.exists
        state = {'deleted': False}

        def exists(p):
            if delete_on_decode and state['deleted'] and os.path.abspath(str(p)) == self.video:
                return False
            return real_exists(p)

        def send_video(**kw):
            raise OSError(2, "No such file or directory", kw.get('thumb') or 'thumb')

        def send_document(**kw):
            # Telegram rejects the upload; meanwhile the file disappeared from disk
            state['deleted'] = True
            os.remove(self.video)
            raise Exception('TelegramFailedToDecode: Failed to decode')

        s.app.send_video.side_effect = send_video
        s.app.send_document.side_effect = send_document
        with mock.patch.object(s.os.path, 'exists', side_effect=exists):
            result = s.send_videos(
                self.message, self.video, caption='cap', duration=10, thumb_file_path=self.thumb,
                info_text='info', msg_id=7, full_video_title='t')
        return result, state

    def test_user_gets_error_when_file_vanished_after_failed_to_decode(self):
        result, state = self._run(delete_on_decode=True)
        self.assertIsNone(result)
        self.assertEqual(self.sender.get_last_send_failure(), 'file_vanished_failed_to_decode')
        send_error = self.stubs['HELPERS.logger']['send_error_to_user']
        self.assertTrue(send_error.called,
                        'user received no message when the file vanished mid-send')


if __name__ == '__main__':
    unittest.main()
