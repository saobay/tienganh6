#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SB_DUNGVIDEO_GH_20261217 — Bo thu giong VieNeu cho trinh dung video
SAOBAY + phieu TTS chon giong VieNeu, chay tren GitHub Actions
(workflow dungvideo-voice.yml), KHONG dung may Mèo 1.

GIAO THUC (giu nguyen phia web trinh dung video):
- Hang cho: R2 data/giang-day/<uid>/dungvideo-voice-queue.json
  {items: [{id, text, voice: "nam"|"nu", voiceName: "Hai Dang"...}]}
  (voiceName ghi ten giong VieNeu co dau, vd "Hải Đăng", "Trúc Ly").
- Ket qua: R2 data/giang-day/<uid>/dungvideo-voice-result-<id>.json
  {id, status: "done", src: "assets/audio/queue/<id>.mp3",
   duration, voiceName, doneAt}
- MP3: R2 dung-video-bai-giang/assets/audio/queue/<id>.mp3
  (loudnorm -16 LUFS nhu ban thu cuc bo truoc day).
Muc nao da co file ket qua thi bo qua (khong thu lai).

PHIEU TTS (cong cu Chuyen van ban thanh giong noi): phieu co
voice dang "vieneu:<Ten giong>" (vd "vieneu:Hải Đăng") thi bo thu nay
thu; phieu mau1..mau4 van do tts_recorder.py (Edge TTS) thu.
Giao thuc phieu giu nguyen: lat recording -> done/error, MP3 tai
audio_key cua phieu.
"""
import json
import os
import subprocess
import sys
import time

import boto3

BUCKET = os.environ.get('R2_BUCKET') or 'saobay-data'
QUEUE_SUFFIX = '/dungvideo-voice-queue.json'
TICKET_MARK = '/tts-tickets/'
VIENEU_PREFIX = 'vieneu:'
MAX_PER_RUN = 20
_s3 = None


def log(msg):
    print(time.strftime('%Y-%m-%d %H:%M:%S') + ' DUNGVIDEO ' + msg, flush=True)


def s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client(
            's3',
            endpoint_url=os.environ['R2_ENDPOINT'],
            aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'],
            aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],
            region_name='auto')
    return _s3


def r2_list(prefix):
    keys = []
    paginator = s3().get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=BUCKET, Prefix=prefix):
        for obj in page.get('Contents') or []:
            keys.append(obj['Key'])
    return keys


def r2_get_json(key):
    try:
        resp = s3().get_object(Bucket=BUCKET, Key=key)
        return json.loads(resp['Body'].read().decode('utf-8'))
    except Exception:
        return None


def r2_exists(key):
    try:
        s3().head_object(Bucket=BUCKET, Key=key)
        return True
    except Exception:
        return False


def r2_put_json(key, obj):
    s3().put_object(Bucket=BUCKET, Key=key,
                    Body=json.dumps(obj, ensure_ascii=False).encode('utf-8'),
                    ContentType='application/json; charset=utf-8')


def r2_put_file(key, path, ctype):
    with open(path, 'rb') as f:
        s3().put_object(Bucket=BUCKET, Key=key, Body=f.read(), ContentType=ctype)


def duration(path):
    return float(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'csv=p=0', path]).decode().strip())


class Synth:
    """Nap VieNeu mot lan cho ca luot chay, chi khi that co viec."""

    def __init__(self):
        self.tts = None
        self.voices = {}

    def synth(self, text, voice_name, out_mp3):
        if self.tts is None:
            try:
                from vieneu import Vieneu
            except ImportError:
                # Chay ghep trong record.yml (workflow rieng chua day qua
                # API duoc): tu cai vieneu chi khi that co viec thu.
                log('cai vieneu==3.8.5 + tokenizers==0.23.3 (lan dau trong luot chay nay)')
                subprocess.run([sys.executable, '-m', 'pip', 'install', '-q',
                                'vieneu==3.8.5', 'tokenizers==0.23.3'], check=True)
                from vieneu import Vieneu
            self.tts = Vieneu()
        if voice_name not in self.voices:
            self.voices[voice_name] = self.tts.get_preset_voice(voice_name)
        audio = self.tts.infer(text, voice=self.voices[voice_name])
        wav = out_mp3 + '.wav'
        self.tts.save(audio, wav)
        subprocess.run(
            ['ffmpeg', '-v', 'error', '-y', '-i', wav,
             '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100',
             '-codec:a', 'libmp3lame', '-b:a', '128k', '-map_metadata', '-1',
             out_mp3], check=True)
        os.remove(wav)
        return duration(out_mp3)


def pending_video_items(keys):
    """[(uid, item)] chua co file ket qua."""
    out = []
    for key in keys:
        if not key.endswith(QUEUE_SUFFIX):
            continue
        uid = key.split('/')[2] if len(key.split('/')) > 2 else ''
        queue = r2_get_json(key) or {}
        for item in queue.get('items') or []:
            rid = str(item.get('id') or '')
            if not rid or not item.get('text'):
                continue
            result_key = 'data/giang-day/%s/dungvideo-voice-result-%s.json' % (uid, rid)
            if r2_exists(result_key):
                continue
            out.append((uid, item))
    return out


def pending_tts_tickets(keys):
    out = []
    for key in keys:
        if TICKET_MARK not in key or not key.endswith('.json'):
            continue
        tk = r2_get_json(key)
        if not isinstance(tk, dict) or tk.get('status') != 'pending':
            continue
        if str(tk.get('voice') or '').startswith(VIENEU_PREFIX):
            out.append((key, tk))
    return out


def main():
    keys = r2_list('data/giang-day/')
    videos = pending_video_items(keys)
    tickets = pending_tts_tickets(keys)
    log('hang cho: %d doan video, %d phieu TTS VieNeu' % (len(videos), len(tickets)))
    if not videos and not tickets:
        return 0
    synth = Synth()
    done = 0
    errors = []

    for uid, item in videos[:MAX_PER_RUN]:
        rid = str(item['id'])
        voice_name = item.get('voiceName') or (
            'Hải Đăng' if item.get('voice') == 'nam' else 'Trúc Ly')
        result_key = 'data/giang-day/%s/dungvideo-voice-result-%s.json' % (uid, rid)
        try:
            mp3 = '/tmp/dungvideo_%s.mp3' % rid
            dur = synth.synth(str(item['text']), voice_name, mp3)
            r2_put_file('dung-video-bai-giang/assets/audio/queue/%s.mp3' % rid,
                        mp3, 'audio/mpeg')
            os.remove(mp3)
            r2_put_json(result_key, {
                'id': rid, 'status': 'done',
                'src': 'assets/audio/queue/%s.mp3' % rid,
                'duration': dur, 'voiceName': voice_name,
                'doneAt': int(time.time() * 1000)})
            done += 1
            log('XONG video %s giong %s %.2fs' % (rid, voice_name, dur))
        except Exception as e:
            errors.append('%s: %s' % (rid, str(e)[:200]))
            log('LOI video %s: %s' % (rid, str(e)[:200]))
            try:
                r2_put_json(result_key, {'id': rid, 'status': 'error',
                                         'error': str(e)[:300]})
            except Exception:
                pass

    for key, tk in tickets[:MAX_PER_RUN]:
        tid = str(tk.get('id') or os.path.basename(key)[:-5])
        voice_name = str(tk.get('voice'))[len(VIENEU_PREFIX):].strip() or 'Trúc Ly'
        audio_key = str(tk.get('audio_key') or ('data/tts-audio/%s.mp3' % tid))
        try:
            tk['status'] = 'recording'
            tk['claimed_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            r2_put_json(key, tk)
            mp3 = '/tmp/tts_vieneu_%s.mp3' % tid
            dur = synth.synth(str(tk.get('text') or ''), voice_name, mp3)
            r2_put_file(audio_key, mp3, 'audio/mpeg')
            os.remove(mp3)
            fresh = r2_get_json(key) or tk
            fresh['status'] = 'done'
            fresh['error'] = None
            fresh['audio_key'] = audio_key
            fresh['duration_sec'] = round(dur, 1)
            fresh['done_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            r2_put_json(key, fresh)
            done += 1
            log('XONG phieu TTS %s giong %s %.2fs' % (tid, voice_name, dur))
        except Exception as e:
            errors.append('%s: %s' % (tid, str(e)[:200]))
            log('LOI phieu TTS %s: %s' % (tid, str(e)[:200]))
            try:
                fresh = r2_get_json(key) or tk
                fresh['status'] = 'error'
                fresh['error'] = str(e)[:200]
                fresh['done_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                r2_put_json(key, fresh)
            except Exception:
                pass

    try:
        r2_put_json('data/gh-audio-worker/dungvideo-last-run.json', {
            'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'runner': 'github-actions', 'done': done, 'errors': errors[:10]})
    except Exception:
        pass
    log('XONG LUOT: %d viec, %d loi' % (done, len(errors)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
