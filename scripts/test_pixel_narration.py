import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave


def test_clone_pause_cleanup_keeps_speech_and_caps_long_internal_gaps():
    import struct
    from scripts.pixel_narration import clean_clone_pauses

    rate = 1000
    speech = [4000, -4000] * 150
    samples = [0] * 2000 + speech + [0] * 3000 + speech + [0] * 1000
    pcm = struct.pack(f'<{len(samples)}h', *samples)
    cleaned = clean_clone_pauses(pcm, rate)
    assert 600 <= len(cleaned) // 2 < 1600
    assert sum(abs(s) == 4000 for (s,) in struct.iter_unpack('<h', cleaned)) == 600
    assert not clean_clone_pauses(bytes(4000), rate)

from scripts.pixel_narration import NARRATION_SPEED, TempoTimeout, change_tempo, load_job, main, split_narration, write_narration


class NarrationTest(unittest.TestCase):
    def test_tempo_retries_the_same_audio_after_ffmpeg_times_out(self):
        pcm = b'\x00\x10' * 24000
        timeout = subprocess.TimeoutExpired('ffmpeg', 15)
        success = subprocess.CompletedProcess([], 0, stdout=b'\x00\x10' * 20000)
        with patch('scripts.pixel_narration.subprocess.run', side_effect=[timeout, success]) as run:
            self.assertEqual(change_tempo(pcm, 24000, 1.2), success.stdout)
        first, second = run.call_args_list
        self.assertEqual(first.args, second.args)
        self.assertEqual(first.kwargs['input'], pcm)
        self.assertEqual(second.kwargs['input'], pcm)
        self.assertGreater(first.kwargs['timeout'], 15)
        self.assertGreater(second.kwargs['timeout'], first.kwargs['timeout'])

    def test_tempo_reports_a_specific_failure_after_two_timeouts(self):
        with patch('scripts.pixel_narration.subprocess.run', side_effect=subprocess.TimeoutExpired('ffmpeg', 15)) as run:
            with self.assertRaises(TempoTimeout):
                change_tempo(b'\x00\x10' * 24000, 24000, 1.2)
        self.assertEqual(run.call_count, 2)

    def test_splits_spoken_sentences_without_dropping_words(self):
        text = '先核对保单。再查免赔额！\n' + '确认住院后的费用项目' * 10
        sentences = split_narration(text)
        self.assertEqual(sentences[:2], ['先核对保单。', '再查免赔额！'])
        self.assertEqual(''.join(sentences), text.replace('\n', ''))
        self.assertTrue(all(len(sentence) <= 48 for sentence in sentences))

    def test_captions_follow_measured_audio_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            lengths = iter([16000, 8000])
            write_narration(output, ['先读保单。', '再核对条款。'], 16000,
                            lambda text: b'\x01\x00' * next(lengths), speed=1)
            with wave.open(str(output / 'narration.wav'), 'rb') as audio:
                self.assertEqual(audio.getframerate(), 16000)
                self.assertEqual(audio.getnframes(), 27200)
            captions = json.loads((output / 'captions.json').read_text())
            self.assertEqual(captions, [[0, 1, '先读保单。'], [1.2, 1.7, '再核对条款。']])

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is required')
    def test_default_speed_matches_video_configuration_and_captions(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            write_narration(output, ['第一句。', '第二句！'], 16000,
                            lambda _: b'\x00\x10' * 32000)
            with wave.open(str(output / 'narration.wav'), 'rb') as audio:
                duration = audio.getnframes() / audio.getframerate()
            captions = json.loads((output / 'captions.json').read_text())
            self.assertAlmostEqual(duration, (2 + .2 + 2) / NARRATION_SPEED, delta=.15)
            self.assertAlmostEqual(captions[-1][1], duration, places=4)

    def test_clone_reference_must_belong_to_job_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            manifest = output / 'job.json'
            manifest.write_text(json.dumps({'body': '保障说明', 'voice': 'clone',
                                            'reference_audio': str(output.parent / 'outside.wav')}))
            with self.assertRaisesRegex(ValueError, '参考音频'):
                load_job(manifest)

    def test_clone_manifest_defaults_to_spark_and_rejects_unknown_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            reference = output / 'reference.wav'
            reference.write_bytes(b'test')
            manifest = output / 'job.json'
            job = {'body': '保障说明', 'voice': 'clone', 'reference_audio': str(reference)}
            manifest.write_text(json.dumps(job))
            self.assertEqual(load_job(manifest)['clone_engine'], 'spark')
            manifest.write_text(json.dumps({**job, 'clone_engine': 'qwen'}))
            self.assertEqual(load_job(manifest)['clone_engine'], 'qwen')
            for unsupported in ('remote', 'unknown'):
                manifest.write_text(json.dumps({**job, 'clone_engine': unsupported}))
                with self.assertRaisesRegex(ValueError, '声音克隆引擎'):
                    load_job(manifest)

    def test_spark_uses_the_configured_local_python_in_offline_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            reference = output / 'reference.wav'
            reference.write_bytes(b'test')
            manifest = output / 'job.json'
            manifest.write_text(json.dumps({
                'body': '先读保单。', 'voice': 'clone', 'clone_engine': 'spark',
                'spark_python': sys.executable, 'spark_root': str(output / 'spark-source'),
                'spark_model_dir': str(output / 'spark-model'),
                'reference_audio': str(reference),
            }))
            with (patch.dict('os.environ', {}, clear=True),
                  patch.object(sys, 'argv', ['pixel_narration.py', '--manifest', str(manifest)]),
                  patch('os.execv') as run):
                self.assertEqual(main(), 0)
                run.assert_called_once_with(sys.executable, [
                    sys.executable, str(Path(__file__).with_name('pixel_narration.py').resolve()),
                    '--manifest', str(manifest), '--run-engine',
                ])
                self.assertEqual(os.environ.get('HF_HUB_OFFLINE'), '1')
                self.assertEqual(os.environ.get('TRANSFORMERS_OFFLINE'), '1')


if __name__ == '__main__':
    unittest.main()
