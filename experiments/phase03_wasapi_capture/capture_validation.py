"""Verify the actual FLOAT WAV and identify deterministic playback markers."""
import numpy as np
import soundfile as sf
from scipy import signal


def test_signal(rate, seconds):
    """Each second: distinct L/R chirps, silence, and two tone amplitudes."""
    n = int(rate * seconds)
    data = np.zeros((n, 2), np.float32)
    for start in range(0, n, rate):
        end = min(start + rate, n)
        t = np.arange(end-start) / rate
        for ch, freq in enumerate((440, 880)):
            marker = t < .08
            data[start:end, ch][marker] = .045 * signal.chirp(
                t[marker], f0=900+ch*700, t1=.08, f1=1500+ch*1100) * np.sin(np.pi*t[marker]/.08)**2
            mask = (t >= .2) & (t < .8)
            data[start:end, ch][mask] = (.02 if start//rate % 2 else .04) * np.sin(2*np.pi*freq*t[mask])
    return data


def reference_check(data, reference, rate):
    if data.shape[1] != 2 or len(data) < rate//4:
        return {"status": "NOT_TESTED", "reason": "Need stereo and enough PCM"}
    marker_len = int(.08 * rate)
    # Match both possible channel orders and use normalized correlation.
    def locate(ch, ref_ch, lo, hi):
        clip = data[lo:hi, ch].astype(np.float64)
        marker = reference[:marker_len, ref_ch].astype(np.float64)
        if len(clip) < len(marker):
            return None, 0.0
        corr = signal.correlate(clip, marker, mode="valid", method="fft")
        e = np.concatenate(([0.], np.cumsum(clip**2)))
        denom = np.sqrt(np.maximum(e[marker_len:]-e[:-marker_len], 1e-20)*np.sum(marker**2))
        scores = corr / denom
        pos = int(np.argmax(scores))
        return lo+pos, float(scores[pos])
    first = min(len(data), int(rate*.98))
    direct = [locate(ch, ch, 0, first) for ch in range(2)]
    swapped = [locate(ch, 1-ch, 0, first) for ch in range(2)]
    swap = sum(x[1] for x in swapped) > sum(x[1] for x in direct)
    found = swapped if swap else direct
    initial = found[0][0]
    if initial is None or min(x[1] for x in found) < .55:
        return {"status": "FAIL", "reason": "Reference markers not reliably found",
                "direct_scores": direct, "swapped_scores": swapped}
    offsets, missing = [], []
    for sec in range(len(reference)//rate):
        expected = initial+sec*rate
        lo, hi = max(0,expected-int(.12*rate)), min(len(data),expected+int(.12*rate)+marker_len)
        pos, score = locate(0, int(swap), lo, hi)
        if pos is None or score < .55:
            missing.append(sec)
        else:
            offsets.append({"second":sec,"offset_frames":pos-expected,"correlation":score})
    jumps = [b["offset_frames"]-a["offset_frames"] for a,b in zip(offsets,offsets[1:])
             if b["second"] == a["second"]+1 and abs(b["offset_frames"]-a["offset_frames"]) > rate*.005]
    return {"status":"PASS" if not swap and not missing and not jumps else "FAIL",
            "channel_swap":swap,"initial_offset_frames":initial,"first_marker_scores":found,
            "marker_offsets":offsets,"missing_markers":missing,"suspected_discontinuity_frames":jumps,
            "note":"Marker check detects some timing anomalies; cannot prove zero dropped frames."}


def validate(path, data, rate, reference=None):
    info = sf.info(path)
    read, actual_rate = sf.read(path, dtype="float32", always_2d=True)
    finite = np.isfinite(read)
    result = {"readable": True, "format":info.format,"subtype":info.subtype,
              "sample_rate":actual_rate,"channels":info.channels,"frames":info.frames,
              "duration":info.duration,"dtype":str(read.dtype),"nan":int(np.isnan(read).sum()),
              "inf":int(np.isinf(read).sum()),"exact_pcm_match":bool(np.array_equal(read,data)),
              "peak":float(np.max(np.abs(read))) if read.size and finite.all() else None,
              "rms":np.sqrt(np.mean(read.astype(np.float64)**2,axis=0)).tolist() if read.size and finite.all() else None,
              "clipping_samples":int(np.count_nonzero(np.abs(read)>=1)),
              "silence_frame_ratio":float(np.mean(np.max(np.abs(read),axis=1)<1e-5)) if len(read) else None}
    result["status"] = "PASS" if (info.format=="WAV" and info.subtype=="FLOAT" and
                                 actual_rate==rate and read.shape==data.shape and len(read)>0
                                 and finite.all() and result["exact_pcm_match"]) else "FAIL"
    result["reference"] = reference_check(read,reference,rate) if reference is not None else {"status":"NOT_TESTED"}
    return result
