"""Run Korean TTS to a private temporary file and recognise it locally without opening a mic."""
import base64
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from skydive import voice
    if not voice.status()["fallback"]:
        raise SystemExit("Install the optional offline Whisper model first.")
    import av
    import numpy as np
    with TemporaryDirectory() as temp:
        sample = Path(temp)/"phrase.aiff"
        subprocess.run(["/usr/bin/say","-v","Yuna","-o",str(sample),"-f","-"],
                       input="계산기를 열어 주세요.".encode(),timeout=15,check=True)
        with av.open(str(sample)) as source:
            resample = av.AudioResampler(format="flt", layout="mono", rate=16000)
            parts = [f.to_ndarray().reshape(-1) for frame in source.decode(audio=0)
                     for f in resample.resample(frame)]
            parts.extend(f.to_ndarray().reshape(-1) for f in resample.resample(None))
        pcm = np.concatenate(parts).astype("<f4").tobytes()
        packet = json.dumps(dict(ok=True,rate=16000,pcm=base64.b64encode(pcm).decode())).encode()
        result = subprocess.run([sys.executable,"-I","-B",str(Path(voice.__file__).resolve()),"--decode"],
                                input=packet,capture_output=True,timeout=40,env=voice._environment(),check=True)
        transcript = voice._packet(result.stdout)["text"]
        print("Yuna → Whisper:", transcript)
        if transcript.replace(" ","").rstrip(".") != "계산기를열어주세요":
            raise SystemExit("Unexpected recognition")


if __name__ == "__main__":
    main()
