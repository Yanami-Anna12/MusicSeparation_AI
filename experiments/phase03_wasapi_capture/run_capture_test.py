"""Execute an isolated capture; write PCM and diagnostic artifacts after stop."""
import argparse
import json
import logging
import time
import uuid
from datetime import datetime
from pathlib import Path

import soundfile as sf
import numpy as np
from audio_capture import AudioCapture
from capture_validation import test_signal, validate
from device_inspector import pa


def run(label, seconds, play=False, device=None, stop_after=None, max_seconds=300, max_bytes=256*1024**2,
        interrupt=False, expect_silence=False, play_silence=False):
    if not label or any(not (c.isalnum() or c in "_-") for c in label):
        raise ValueError("Label must contain only letters, digits, underscores or hyphens")
    if seconds <= 0 or (play and seconds < 2) or (stop_after is not None and stop_after < 0):
        raise ValueError("Invalid capture duration")
    directory = Path(__file__).parent/"output"/(datetime.now().strftime("%Y%m%d_%H%M%S")+"_"+label+"_"+uuid.uuid4().hex[:6])
    directory.mkdir()
    log = logging.getLogger(label)
    handler = logging.FileHandler(directory/"capture.log", encoding="utf8")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    capture = AudioCapture(device, seconds, max_seconds, max_bytes)
    reference = None
    try:
        capture.start()
        if play or play_silence:
            # Play through the actual default WASAPI render endpoint. No volume changes.
            p = capture.manager
            host = p.get_host_api_info_by_type(pa.paWASAPI)
            candidates = []
            for index in range(p.get_device_count()):
                endpoint = p.get_device_info_by_index(index)
                if endpoint["hostApi"] != host["index"] or not endpoint["maxOutputChannels"]:
                    continue
                try:
                    analogue = p.get_wasapi_loopback_analogue_by_dict(endpoint)
                except (LookupError, OSError):
                    continue
                if analogue["index"] == capture.metadata["device"]["index"]:
                    candidates.append(endpoint)
            if len(candidates) != 1 or capture.buffer.channels != 2 or candidates[0]["maxOutputChannels"] < 2:
                raise ValueError("Cannot uniquely match a stereo render endpoint to selected loopback")
            d = candidates[0]
            capture.metadata["playback_device"] = d
            rate = capture.buffer.rate
            playback = (np.zeros((int(rate*seconds),2),np.float32) if play_silence
                        else test_signal(rate, int(seconds-1)))
            if play:
                reference = playback
                playback = np.concatenate((np.zeros((int(.15*rate),2),np.float32),
                                           reference,np.zeros((int(1.5*rate),2),np.float32)))
                capture.metadata["reference_seconds"] = len(reference)/rate
                capture.metadata["playback_pcm_seconds"] = len(playback)/rate
            if play_silence and stop_after is not None:
                # Keep an active silent renderer while testing explicit stop/interruption.
                def silence_callback(in_data, count, timing, flags):
                    return (bytes(count*8), pa.paContinue)
                with capture.manager.open(format=pa.paFloat32,channels=2,rate=rate,output=True,
                                          output_device_index=d["index"],frames_per_buffer=1024,
                                          stream_callback=silence_callback):
                    time.sleep(stop_after)
                    if interrupt:
                        raise KeyboardInterrupt("controlled interruption test")
            else:
                with capture.manager.open(format=pa.paFloat32,channels=2,rate=rate,output=True,
                                          output_device_index=d["index"],frames_per_buffer=1024) as stream:
                    time.sleep(.2)
                    stream.write(playback.tobytes())
        if stop_after is not None and not play_silence:
            time.sleep(stop_after)
            if interrupt:
                raise KeyboardInterrupt("controlled interruption test")
        elif stop_after is None and capture.stream is not None:
            capture.wait()
    except KeyboardInterrupt:
        capture.metadata["reason"] = "keyboard_interrupt"
    except Exception as exc:
        capture.metadata["errors"].append(str(exc))
        log.exception("Capture failed")
    finally:
        capture.stop()
    metadata = capture.metadata
    validation = {"status":"FAIL","reason":"No captured frames"}
    if capture.buffer is not None and capture.buffer.frames:
        try:
            data = capture.buffer.float32()
            sf.write(directory/"captured_float32.wav",data,capture.buffer.rate,format="WAV",subtype="FLOAT")
            validation = validate(directory/"captured_float32.wav",data,capture.buffer.rate,reference)
            if expect_silence:
                validation["silence_test"] = ("PASS" if validation["silence_frame_ratio"] is not None
                                              and validation["silence_frame_ratio"] >= .99 else "FAIL")
            metadata["conversion"] = ("none" if capture.buffer.dtype.name=="float32" else
                                      "signed integer PCM divided by full-scale; float32 rounding possible")
            metadata["materialized_array_bytes"] = data.nbytes
        except Exception as exc:
            metadata["errors"].append(str(exc))
            log.exception("Output validation failed")
    expected_stop = metadata["reason"] in ("frame_limit","cache_limit","user_stop","keyboard_interrupt")
    reference_ok = not play or validation.get("reference", {}).get("status") == "PASS"
    silence_ok = not expect_silence or validation.get("silence_test") == "PASS"
    passed = (expected_stop and metadata["callback_stopped"] and metadata["stream_closed"]
              and metadata["manager_terminated"] and not metadata["errors"]
              and not metadata["overflow_events"] and validation["status"] == "PASS" and reference_ok and silence_ok)
    metadata["status"] = "PASS" if passed else "FAIL"
    for filename, content in (("capture_metadata.json",metadata),("capture_validation.json",validation)):
        (directory/filename).write_text(json.dumps(content,indent=2,ensure_ascii=True),encoding="utf8")
    log.info("Capture status %s; %s frames; stop %s",metadata["status"],metadata.get("frames"),metadata["reason"])
    log.removeHandler(handler)
    handler.close()
    print(directory.name,metadata["status"],metadata.get("frames"),metadata.get("reason"),flush=True)
    return directory,metadata,validation


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds",type=float,default=10)
    parser.add_argument("--label",default="manual")
    parser.add_argument("--play-test",action="store_true")
    parser.add_argument("--device",type=int)
    parser.add_argument("--stop-after",type=float)
    parser.add_argument("--max-seconds",type=float,default=300)
    parser.add_argument("--max-bytes",type=int,default=256*1024**2)
    parser.add_argument("--interrupt",action="store_true")
    parser.add_argument("--expect-silence",action="store_true")
    parser.add_argument("--play-silence",action="store_true")
    args=parser.parse_args()
    _,metadata,_=run(args.label,args.seconds,args.play_test,args.device,args.stop_after,args.max_seconds,args.max_bytes,args.interrupt,args.expect_silence or args.play_silence,args.play_silence)
    raise SystemExit(0 if metadata["status"]=="PASS" else 1)
