import json
import os
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from scripts.pixel_narration import load_job, main, split_narration, write_narration


class NarrationTest(unittest.TestCase):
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
    def test_default_speed_is_one_and_a_half_and_captions_match(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            write_narration(output, ['第一句。', '第二句！'], 16000,
                            lambda _: b'\x00\x10' * 32000)
            with wave.open(str(output / 'narration.wav'), 'rb') as audio:
                duration = audio.getnframes() / audio.getframerate()
            captions = json.loads((output / 'captions.json').read_text())
            self.assertAlmostEqual(duration, (2 + .2 + 2) / 1.5, delta=.15)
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
