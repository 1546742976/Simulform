"""Fetch public fixtures at pinned revisions. Never overwrite edited board files."""

import json
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / ".work" / "boards"
LOOP = "Het-Bhavsar/loop0/2decccd0bcca7d2fabbeae3828787dd5160bf469/hardware/"
AVA = "AvaotaSBC/Avaota-A1/bbd81c54c9a971e8fd9397fec958a9d9afebdffe/hardware/v1.4/"
CARD = "XuanyouLiu/pcb-business-card/7ae4b4e6819ee910bd98a85e3823cb332e783087/altium/"
SOURCES = [
    LOOP + "easyeda/Loop0.epro2",
    LOOP + "charger-board/pcb/Loop0_Charger_Board.PcbDoc",
    LOOP + "charger-board/production/Loop0_Charger_Board_IPC-D-356A.ipc",
    LOOP + "charger-board/production/Loop0_Charger_Board_gerber.zip",
    LOOP + "charging-coil/pcb/Loop0_Charging_Coil.PcbDoc",
    LOOP + "main-board/pcb/Loop0_Main_Board.PcbDoc",
    LOOP + "sensor-board/pcb/Loop0_Sensor_Board.PcbDoc",
    AVA + "02_PCB/ProDoc_PCB1_2024-05-20.epro",
    AVA + "03_GERBER/Gerber_PCB1_2024-05-20.zip",
    CARD + "PCB_Business_Card.PcbDoc",
    CARD + "PCB_Business_Card.PrjPcb",
    "AlexGolovko/UltrasonicDeeper/1ba04c732ad30300dcb48b691b95a89c3202319c/hardware/pcb/hardcore-sonar-0.4/pcb.json",
]


def check(fetch=False):
    lock = json.loads((ROOT / "docs" / "boards.lock.json").read_text("utf8"))
    for item in SOURCES:
        p = DIR / Path(item).name
        if not p.is_file() and fetch:
            print("Downloading", p.name)
            with urlopen("https://raw.githubusercontent.com/" + item, timeout=100) as stream:
                data = stream.read()
            if sha256(data).hexdigest() != lock[p.name]:
                raise RuntimeError("Checksum mismatch " + item)
            DIR.mkdir(parents=True, exist_ok=True)
            with p.open("xb") as fp:
                fp.write(data)
        if sha256(p.read_bytes()).hexdigest() != lock[p.name]:
            raise RuntimeError("Fixture changed " + str(p))


if __name__ == "__main__":
    check(fetch=True)
    print(f"Confirmed {len(SOURCES)} board and production files")
