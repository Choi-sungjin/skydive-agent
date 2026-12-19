"""Opt-in real local synthesis → offline Whisper. No input device or speakers."""
from pathlib import Path
import base64
import json
import subprocess
import sys
import tempfile

SPOKEN = ("브라우저에서 첫 번째 사이트를 열고 화면에 보이는 제목을 메모해 주세요. "
          "다시 브라우저로 돌아가서 확인하고 메모를 피디에프로 만들어서 파인더에서 선택해 주세요.")


def synthesize(phrase=SPOKEN):
    import av
    import numpy as np
    from skydive import voice
    if not voice.status()["fallback"]:
        raise RuntimeError("local_voice_model_needed")
    with tempfile.TemporaryDirectory() as tmp:
        sample = Path(tmp) / "speech.aiff"
        subprocess.run(["/usr/bin/say","-v","Yuna","-r","165","-o",str(sample),"-f","-"],
                       input=phrase.encode(),timeout=20,check=True)
        with av.open(str(sample)) as source:
            resample = av.AudioResampler(format="flt",layout="mono",rate=16000)
            parts = [f.to_ndarray().reshape(-1) for frame in source.decode(audio=0)
                     for f in resample.resample(frame)]
            parts.extend(f.to_ndarray().reshape(-1) for f in resample.resample(None))
        pcm = np.concatenate(parts).astype("<f4").tobytes()
        packet = json.dumps(dict(ok=True,rate=16000,pcm=base64.b64encode(pcm).decode())).encode()
        return packet


def dictate(phrase=SPOKEN):
    from skydive import voice
    result = subprocess.run([sys.executable,"-I","-B",str(Path(voice.__file__).resolve()),"--decode"],
                            input=synthesize(phrase),capture_output=True,timeout=60,env=voice._environment(),check=True)
    return voice._packet(result.stdout)["text"]


if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    print(dictate())
