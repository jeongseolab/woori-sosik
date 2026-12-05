"""연습장(스킬샷 피하기) 의 3D 챔피언 모델을 만든다. 개발자 PC 에서 한 번 돌리는 도구다(서버는 안 쓴다).

롤이 설치된 PC 의 게임 파일(Game/DATA/FINAL/Champions/<챔피언>.wad.client) 에서
모델(.skn) · 뼈대(.skl) · 애니메이션(.anm) 을 꺼내고, 텍스처는 CommunityDragon 이 PNG 로 풀어 둔 것을 받는다.
뼈대와 애니메이션은 CommunityDragon 에 없어서 게임 파일이 있어야 한다.

애니메이션은 브라우저가 계산하지 않아도 되게 프레임마다 "스킨 행렬"(관절의 전역 행렬 × 바인드 역행렬) 로
미리 구워 둔다. 화면은 정점마다 이 행렬 네 개를 가중치로 섞기만 한다.

결과(static/dodge/models/):
  <키>.bin   모델 + 구운 애니메이션(아래 형식)
  <키>.webp  텍스처
  index.json { 키: { "h": 체력바를 띄울 높이(유닛), "anims": [...] } }   키는 챔피언 영문 이름 소문자(ezreal, chogath)

.bin 형식(리틀 엔디언)
  "LMDL" u32 버전(1)
  u32 정점 수 V, u32 인덱스 수 I, u32 영향 뼈 수 B, u32 애니메이션 수 A
  f32 키(체력바 높이: 머리 관절 + 35, 없으면 정점 높이 95% · × skinScale), f32 skinScale
  f32 위치[V×3]          바인드 자세(롤 모델 좌표: y 가 위)
  u16 UV[V×2]            0~65535
  u8 뼈[V×4], u8 가중치[V×4](합 255)
  u16 인덱스[I] (+ 4바이트 맞춤)
  애니메이션 A 개: char 이름[12], f32 fps, u32 프레임 수 F, f16 행렬[F×B×12] (3×4, 행 우선) (+ 4바이트 맞춤)

쓰는 법:
  pip install xxhash zstandard numpy pillow
  python tools/champ_models.py                      # 연습장에 나오는 챔피언(스킬 쓰는 적) + 이즈리얼
  python tools/champ_models.py --mobility           # 내 챔피언으로 고르는 챔피언(MOBILITY, PASSIVE, GUARD, SHIELD, MORE)
  python tools/champ_models.py ahri jinx            # 고른 챔피언만(내 챔피언으로 쓰려면)
  python tools/champ_models.py --all                # 모든 챔피언
  python tools/champ_models.py --kite --anims       # 카이팅 연습 챔피언(KITE·CHASERS) 의 동작만 다시(평타·죽기)
  python tools/champ_models.py --game "D:/Riot Games/League of Legends"
"""
import argparse
import io
import json
import math
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request

import numpy as np
import xxhash
import zstandard
from PIL import Image

CDRAGON = "https://raw.communitydragon.org/latest/"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "static", "dodge", "models")
# 연습장에서 스킬을 쓰는 챔피언(static/dodge.js 의 SKILLS) 과 그 스킬(Q=1 … R=4)
CASTERS = {"morgana": [1], "lux": [1, 4], "zyra": [3], "nidalee": [1], "brand": [1, 2], "ahri": [3],
           "velkoz": [1, 3], "xerath": [2, 3], "ezreal": [1], "leona": [3, 4], "veigar": [1, 2, 3],
           "blitzcrank": [1], "thresh": [1], "jinx": [2], "ashe": [4], "karthus": [1], "chogath": [1],
           "syndra": [1], "jhin": [2], "yone": [1]}
# 나중에 내 챔피언으로 고르면 쓸 이동기(바로 쓰는 돌진·순간이동, 대상 지정·차징·패시브 제외) 와 그 스킬(Q=1 … R=4)
MOBILITY = {"ezreal": 3, "lucian": 3, "graves": 3, "vayne": 1, "corki": 2, "tristana": 2, "gragas": 3, "gnar": 3,
            "kindred": 1, "caitlyn": 3, "ahri": 4, "fizz": 3, "riven": 3, "sejuani": 1, "malphite": 4, "sylas": 3,
            "zeri": 3, "tryndamere": 3, "renekton": 3, "ornn": 3, "rakan": 2, "aatrox": 3, "kled": 3, "kayn": 1,
            "khazix": 3, "naafiri": 3, "aurora": 2, "belveth": 1, "gwen": 3, "fiora": 1, "pyke": 3, "shen": 3,
            "urgot": 3, "galio": 3, "zoe": 4, "kassadin": 4, "shaco": 1, "leblanc": 2, "ekko": 3, "akali": 3,
            "yone": 3}
# 패시브로 움직이는 챔피언(스킬을 쓰면 패시브 돌진이 따라 나온다) 과 그 스킬(Q=1 … R=4)
PASSIVE = {"kalista": [1], "ambessa": [1, 2, 3, 4]}
# 움직이지 않고 적 스킬을 막는 스킬(피오라 W 응수, 시비르 E 주문 보호막, 야스오 W 바람 장막 …) 과 그 스킬(Q=1 … R=4)
GUARD = {"fiora": [2], "tryndamere": [4], "kindred": [4], "sivir": [3], "nocturne": [2], "yasuo": [2], "samira": [2],
         "vladimir": [2], "olaf": [4]}
# 자기에게 보호막을 거는 스킬(럭스 W, 카르마 E, 모르가나 E …) 과 그 스킬(Q=1 … R=4)
SHIELD = {"lux": [2], "karma": [3], "janna": [3], "lulu": [3], "diana": [2], "orianna": [3], "morgana": [3]}
# 그 밖에 내 챔피언이 쓰는 스킬(이동 속도 증가·투명·되감기 …) 과 그 스킬(Q=1 … R=4). 동작 클립이 없는 스킬(르블랑 R·카직스 R·마스터 이 R) 은 뺀다
MORE = {"riven": [1], "akali": [2, 4], "pyke": [2], "ekko": [4], "aurora": [4], "rakan": [4], "sivir": [4], "kassadin": [1],
        "ahri": [2], "lulu": [2], "orianna": [2], "kayn": [3], "garen": [1, 2], "hecarim": [3, 4], "rammus": [1], "twitch": [1],
        "teemo": [2], "blitzcrank": [2], "zilean": [3], "sona": [2, 3], "kennen": [3], "draven": [2], "volibear": [1], "udyr": [3],
        "masteryi": [], "warwick": [4], "bard": [3], "poppy": [2], "khazix": [], "naafiri": [2]}
# 나피리 W 는 롤 스킬 이름이 NaafiriR 이라 동작이 Spell4Dash(서 있으면 Spell4_Idle, 움직이면 Spell4_Run) 다.
# 스킬 동작으로 기본 규칙(Spell1·Spell1_0·Spell1_Base → spell1 로 시작하는 것) 대신 쓸 클립.
# 쓰레쉬 Q 는 기본이 Spell1_Dash(끌려간 적에게 날아가는 두 번째 동작) 라 던지는 Spell1_In,
# 사일러스 E 는 Spell3 이 0.1초 조각이라 돌진 Spell3_Dash, 트리스타나 W 는 Spell2_In(0.27초, 뛰기 시작만)·Spell2_Mid(이미 떠 있는 데서 시작) 대신
# 뛰어올라 내려앉기까지 다 든 Spell2_LNG(1.33초: 0.8초 날고 나머지는 착지)
# 롤 스킬 데이터의 mAnimationName 이 스킬 칸 번호와 다른 것(로컬 16.19 로 확인, 2026-10-06): 롤이 그 스킬에 실제로 재생하는 클립.
# 소나 Q·W·E 는 모두 Spell1, 바드 W·E 는 Spell3·Spell2, 조이 W·R 은 Spell4·Spell2 처럼 동작 번호가 칸과 다르다.
# 블라디미르 W 는 가라앉기(Spell2Down) 만, 떠오르기는 따로(spell2up)
SPELL_CLIPS = {("corki", 2): ["Spell3"], ("gragas", 3): ["Spell1"], ("gnar", 3): ["Spell2"], ("kindred", 4): ["Spell2"],
               ("zoe", 4): ["Spell2"], ("sivir", 3): ["Spell2"], ("sivir", 4): ["Spell2"], ("orianna", 2): ["Spell1"],
               ("vladimir", 2): ["Spell2Down"], ("blitzcrank", 2): ["Spell3"], ("zilean", 3): ["Spell1"],
               ("sona", 2): ["Spell1"], ("sona", 3): ["Spell1"], ("udyr", 3): ["Spell2"], ("bard", 3): ["Spell2"],
               ("thresh", 1): ["Spell1_In"], ("kindred", 1): ["Spell1Back"], ("sylas", 3): ["Spell3_Dash"], ("tristana", 2): ["Spell2_LNG"],
               ("riven", 1): ["Spell1A"], ("rakan", 4): ["Spell4_Into"], ("naafiri", 2): ["Spell4_Idle"],
               ("yone", 3): ["Spell3_Spirit"],
               # 요네 Q3(적 스킬): 롤 Spell1C = Spell1C_In(시전) → Spell1C_Dash(돌진) → Spell1C_Out(0.07초) → 서 있으면 Spell1C_ToIdle.
               # 시전은 spell1, 돌진은 q3dash, 마무리는 q3out(ToIdle. Out 은 두 프레임이라 Out 의 이펙트만 켠다)
               ("yone", 1): ["Spell1C_In"],
               # 아지르 E: Spell3_Dash 는 돌진 동작(해시로만 적힌 클립, azir_spell3_dash.anm 2초) → 한 프레임짜리 LOOP 순서.
               # 이어 붙이기는 마지막(반복) 부분을 고르는 규칙이라 한 프레임에 굳어 있었다
               ("azir", 3): ["{8f2d4d45}"]}
# 스킬 말고 따로 굽는 동작: 이름 → 클립 이름 후보(칼리스타 Q 뒤의 패시브 돌진).
# 암베사는 스킬마다 패시브 돌진 동작이 따로 있다(해시로만 적힌 클립: passivedash_spell1a·1b·2·3·4·4_fail.anm),
# Q2(Spell1B), R 내려찍기(spell4_hit). spell4 는 R 시전(Spell4_Windup)
# 갈리오 E 는 돌진 전에 뒤로 빠지는 시전 동작(windup3) 이 따로
# skrun: 이속 스킬 중의 달리기(가렌 Q·파이크 W …). 리븐 Q 는 세 번 동작이 다르고, 아칼리 R 은 두 번째 돌진 동작이 따로
# 방향별 클립(롤 그래프 ConditionFloat + LookAtSpellTargetAngle): 이즈리얼 E Spell3_±90·±180, 칼리스타 패시브 Spell1_Dash_±90·±180
EXTRA_CLIPS = {"kalista": {"dash": ["Spell1_Dash_0", "Attack1_Dash_0"], "dash90": ["Spell1_Dash_90"], "dashm90": ["Spell1_Dash_-90"],
                           "dash180": ["Spell1_Dash_180"], "dashm180": ["Spell1_Dash_-180"]},
               # 킨드레드 Q: 보는 쪽 기준 앞·오른쪽·왼쪽(뒤는 spell1). 케인 Q: 돌진(kdash) 뒤 회전베기(spell1 = Spell1_Circle)
               "kindred": {"kqf": ["Spell1Forward"], "kqr": ["Spell1Right"], "kql": ["Spell1Left"]}, "kayn": {"skrun": ["Spell3_Run"], "kdash": ["Spell1_Dash"]},
               "ezreal": {"e90": ["Spell3_90"], "em90": ["Spell3_-90"], "e180": ["Spell3_180"], "em180": ["Spell3_-180"],
                          "eexit": ["Spell3_Exit_NoTarget_Idle"]},
               # 트리스타나 W: 시전(Spell2_In) 뒤 거리에 따라 짧은·중간 점프(공중에서 시작). 긴 점프는 spell2(Spell2_LNG)
               "tristana": {"spell2in": ["Spell2_In"], "spell2s": ["Spell2_Shrt"], "spell2m": ["Spell2_Mid"]},
               "vladimir": {"spell2up": ["Spell2Up"]},
               "riven": {"spell1b": ["Spell1B"], "spell1c": ["Spell1C"]}, "akali": {"spell4b": ["Spell4_Dash2"]},
               "warwick": {"dash4": ["Spell4Dash"]}, "pyke": {"skrun": ["Spell2_Move"]},
               "rakan": {"skrun": ["Spell4_Run"]}, "galio": {"windup3": ["Spell3_Windup"]}, "hecarim": {"skrun": ["Spell3run"]}, "twitch": {"skrun": ["Run_Stealth"]},
               "volibear": {"skrun": ["Spell1_Run"]}, "udyr": {"skrun": ["Spell3_Run"]}, "masteryi": {"skrun": ["Run_Haste"]},
               "poppy": {"skrun": ["Spell2_Run"]},
               # 요네 E: 영혼 상태 달리기, 남은 몸(밀려나며 서기·서 있기), 몸으로 돌아가는 돌진과 도착
               "yone": {"skrun": ["Spell3_Run01"], "bodyin": ["Spell3_BodyIn"], "body": ["Spell3_BodyLoop"],
                        "back": ["Spell3_Dash"], "out": ["Spell3_Out"], "q3dash": ["Spell1C_Dash"], "q3out": ["Spell1C_ToIdle"]}, "naafiri": {"skrun": ["Spell4_Run"]}, "garen": {"skrun": ["Run_Spell1"]}, "khazix": {"skrun": ["Run_Haste"]},
               "ambessa": {"spell1b": ["Spell1B"], "dash1": ["{99834a45}"], "dash1b": ["{6e4a0e24}"], "dash2": ["{5ed08d9d}"],
                           "dash3": ["{ed14ca10}"], "miss4": ["{0e9701b2}"], "hit4": ["Spell4_Hit_ToIdle"]}}
# 21.0.0 에 더한 챔피언(연습장 내 챔피언으로 고를 수 있게) 과 그 스킬(Q=1 … R=4). 스킬이 없는 챔피언은 [] (서 있기·달리기만)
NEW21 = {"akshan": [2],
         "alistar": [2, 4],
         "amumu": [1],
         "anivia": [],
         "annie": [3],
         "aphelios": [],
         "ashe": [],
         "aurelionsol": [2],
         "azir": [2, 3],
         "brand": [],
         "braum": [3],
         "briar": [1],
         "camille": [4],
         "cassiopeia": [],
         "chogath": [],
         "darius": [4],
         "drmundo": [4],
         "elise": [],
         "evelynn": [4],
         "fiddlesticks": [4],
         "gangplank": [2],
         "illaoi": [2],
         "irelia": [1, 2],
         "ivern": [1, 3],
         "jarvaniv": [1, 3, 4],
         "jax": [1, 3],
         "jayce": [1],
         "jhin": [],
         "jinx": [],
         "kaisa": [3],
         "karthus": [],
         "katarina": [2, 3],
         "kayle": [2, 4],
         "kogmaw": [],
         "ksante": [2, 3],
         "leesin": [1, 2],
         "leona": [3],
         "lillia": [],
         "lissandra": [3, 4],
         "locke": [2, 3],
         "malzahar": [],
         "maokai": [2],
         "mel": [2],
         "milio": [3, 4],
         "missfortune": [2],
         "monkeyking": [2, 3],
         "mordekaiser": [],
         "nami": [],
         "nasus": [],
         "nautilus": [1, 2],
         "neeko": [2],
         "nidalee": [2],
         "nilah": [2, 3],
         "nunu": [],
         "pantheon": [2, 3, 4],
         "qiyana": [3],
         "quinn": [3, 4],
         "reksai": [3],
         "rell": [2, 3],
         "renata": [],
         "rengar": [4],
         "rumble": [2],
         "ryze": [4],
         "senna": [3],
         "seraphine": [2],
         "sett": [1],
         "shyvana": [2],
         "singed": [4],
         "sion": [2],
         "skarner": [2],
         "smolder": [3],
         "soraka": [],
         "swain": [],
         "syndra": [],
         "tahmkench": [2],
         "taliyah": [],
         "talon": [4],
         "taric": [2, 4],
         "thresh": [2],
         "trundle": [2],
         "twistedfate": [4],
         "varus": [],
         "veigar": [],
         "velkoz": [],
         "vex": [2, 4],
         "vi": [4],
         "viego": [4],
         "viktor": [],
         "xayah": [4],
         "xerath": [],
         "xinzhao": [3, 4],
         "yorick": [],
         "yunara": [3],
         "yuumi": [3],
         "zaahen": [3, 4],
         "zac": [3],
         "zed": [2, 4],
         "ziggs": [2],
         "zyra": [],
         "heimerdinger": [],
         "hwei": []}
# NEW21 스킬의 동작: 롤 스킬 데이터의 mAnimationName(칸 번호와 다른 것만. Idle1·Run·Crit 처럼 돌진 동작을 스크립트가 따로 트는 것은 빼고 칸 번호 동작)
SPELL_CLIPS_NEW21 = {("jarvaniv", 4): ["Spell3"], ("jax", 1): ["Spell2"], ("katarina", 3): ["Spell2"], ("lissandra", 4): ["Spell4_Self"], ("missfortune", 2): ["Spell1"], ("nautilus", 2): ["Spell1"], ("pantheon", 3): ["Spell3_Cast"], ("singed", 4): ["Spell2"], ("thresh", 2): ["Spell3"], ("twistedfate", 4): ["Spell1"], ("zac", 3): ["Spell3_Windup"], ("zed", 2): ["Spell2_Cast"],
                     # 스킬 칸 클립이 없는 것: 니코 W 는 투명해져 달리는 동작, 카이사 E 는 E 자세로 들어가는 동작
                     ("neeko", 2): ["Spell2_Run"], ("kaisa", 3): ["Idle_to_E"]}
SPELL_CLIPS.update(SPELL_CLIPS_NEW21)
FPS = 15
# 스킬·돌진 동작은 빨라서 15 프레임으로는 프레임 사이에 뼈가 크게 돈다(한 프레임에 90° 넘게) → 두 배로 굽는다.
# 서 있기·달리기는 느려서 15 그대로(파일 크기)
FAST_FPS = 30
SLOW_ANIMS = ("idle", "run", "toidle", "torun")
TEX_SIZE = 512


# ── WAD ──
class Wad:
    def __init__(self, path):
        self.f = open(path, "rb")
        magic, major, _minor = struct.unpack("<2sBB", self.f.read(4))
        if magic != b"RW" or major < 3:
            raise ValueError("모르는 WAD 형식")
        self.f.read(256 + 8)
        count = struct.unpack("<I", self.f.read(4))[0]
        self.entries = {}
        for _ in range(count):
            h, off, csize, size, tb, _dup, _sub, _chk = struct.unpack("<QIIIBBHQ", self.f.read(32))
            self.entries[h] = (off, csize, size, tb & 0xF)

    @staticmethod
    def key(path):
        return xxhash.xxh64(path.lower().encode()).intdigest()

    def has(self, path):
        return self.key(path) in self.entries

    def read(self, path):
        return self.read_hash(self.key(path))

    def read_hash(self, h):
        off, csize, size, kind = self.entries[h]
        self.f.seek(off)
        data = self.f.read(csize)
        if kind == 0:
            return data
        if kind in (3, 4):
            i = data.find(b"\x28\xb5\x2f\xfd")      # 여러 토막이면 앞에 압축 안 한 토막이 붙어 있을 수 있다
            return data[:max(0, i)] + zstandard.ZstdDecompressor().decompress(data[i:], max_output_size=size)
        raise ValueError("모르는 압축 %d" % kind)


# ── 읽기 도구 ──
class R:
    def __init__(self, data, pos=0):
        self.d, self.p = data, pos

    def u(self, fmt):
        v = struct.unpack_from("<" + fmt, self.d, self.p)
        self.p += struct.calcsize("<" + fmt)
        return v if len(v) > 1 else v[0]


def elf_hash(name):
    h = 0
    for ch in name.lower():
        h = ((h << 4) + ord(ch)) & 0xFFFFFFFF
        high = h & 0xF0000000
        if high:
            h ^= high >> 24
        h &= ~high & 0xFFFFFFFF
    return h


def read_skn(data):
    r = R(data)
    magic, major, _minor = r.u("IHH")
    if magic != 0x00112233:
        raise ValueError("skn 이 아님")
    subs = []
    for _ in range(r.u("I")):
        name = r.d[r.p:r.p + 64].split(b"\0")[0].decode(); r.p += 64
        vs, vc, is_, ic = r.u("IIII")
        subs.append(dict(name=name, vstart=vs, vcount=vc, istart=is_, icount=ic))
    if major == 4:
        r.u("I")
    icount, vcount = r.u("II")
    vsize = 52
    if major == 4:
        vsize, _vtype = r.u("II")
        r.u("10f")
    idx = np.frombuffer(data, "<u2", icount, r.p).copy()
    r.p += icount * 2
    raw = np.frombuffer(data, np.uint8, vcount * vsize, r.p).reshape(vcount, vsize)
    return dict(subs=subs, idx=idx,
                pos=raw[:, 0:12].copy().view("<f4").reshape(-1, 3),
                bones=raw[:, 12:16].copy(),
                weights=raw[:, 16:32].copy().view("<f4").reshape(-1, 4),
                uv=raw[:, 44:52].copy().view("<f4").reshape(-1, 2))


def read_skl(data):
    r = R(data)
    _size, token = r.u("II")
    if token != 0x22FD4FC3:
        return read_skl_legacy(data)
    r.u("I"); r.u("H")
    jcount = r.u("H")
    icount = r.u("I")
    joints_off, _jidx, infl_off = r.u("3i")
    joints = []
    for i in range(jcount):
        jr = R(data, joints_off + i * 100)
        _flags, _jid, parent, _pad = jr.u("HhhH")
        jr.u("If")
        t, s, q = jr.u("3f"), jr.u("3f"), jr.u("4f")
        jr.u("3f"); jr.u("3f"); jr.u("4f")
        at = jr.p
        s0 = at + jr.u("i")
        joints.append(dict(parent=parent, name=data[s0:data.index(b"\0", s0)].decode(), t=t, s=s, r=q))
    return dict(joints=joints, influences=list(struct.unpack_from("<%dh" % icount, data, infl_off)))


def read_skl_legacy(data):
    if data[:8] != b"r3d2sklt":
        raise ValueError("skl 이 아님")
    r = R(data, 8)
    version = r.u("I")
    r.u("I")
    joints = []
    for i in range(r.u("I")):
        name = data[r.p:r.p + 32].split(b"\0")[0].decode(); r.p += 32
        parent = r.u("i")
        r.u("f")
        m = np.eye(4)
        m[:3, :] = np.array(r.u("12f")).reshape(3, 4)
        joints.append(dict(parent=parent, name=name, gm=m))
    infl = list(range(len(joints)))
    if version == 2:
        n = r.u("I")
        infl = list(struct.unpack_from("<%dI" % n, data, r.p))
    return dict(joints=joints, influences=infl, legacy=True)


def qmat(q):
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def trs(t, q, s):
    m = np.eye(4)
    m[:3, :3] = qmat(q) * np.array(s)[None, :]
    m[:3, 3] = t
    return m


def slerp(a, b, k):
    a, b = np.array(a, float), np.array(b, float)
    d = float(np.dot(a, b))
    if d < 0:
        b, d = -b, -d
    if d > 0.9995:
        q = a + (b - a) * k
        return q / np.linalg.norm(q)
    th = math.acos(min(1.0, d))
    return (a * math.sin((1 - k) * th) + b * math.sin(k * th)) / math.sin(th)


def quat48(b):
    bits = int.from_bytes(b, "little")
    maxi = (bits >> 45) & 3
    s2 = 1.41421356237
    a, bb, c = [((bits >> sh) & 0x7FFF) / 32767.0 * s2 - 1 / s2 for sh in (30, 15, 0)]
    d = math.sqrt(max(0.0, 1 - (a * a + bb * bb + c * c)))
    return [(d, a, bb, c), (a, d, bb, c), (a, bb, d, c), (a, bb, c, d)][maxi]


# 애니메이션 → ({관절 해시: {"t": [(초, 값)], "r": [...], "s": [...]}}, 길이 초)
def read_anm(data):
    magic, version = data[:8], struct.unpack_from("<I", data, 8)[0]
    if magic == b"r3d2canm":
        return read_canm(data)
    if magic != b"r3d2anmd":
        raise ValueError("anm 이 아님")
    return {5: read_anm_v5, 4: read_anm_v4}.get(version, read_anm_v3)(data)


def _track(out, h):
    return out.setdefault(h, {"t": [], "r": [], "s": []})


def read_anm_v5(data):
    r = R(data, 12)
    r.u("4I")
    tracks, frames = r.u("ii")
    fdur = r.u("f")
    jh, _asset, _time, vec, quat, fr = [o + 12 for o in r.u("6i")]
    vecs = [struct.unpack_from("<3f", data, vec + i * 12) for i in range((quat - vec) // 12)]
    quats = [quat48(data[quat + i * 6:quat + i * 6 + 6]) for i in range((jh - quat) // 6)]
    hashes = struct.unpack_from("<%dI" % tracks, data, jh)
    out = {}
    for f in range(frames):
        for k, h in enumerate(hashes):
            ti, si, ri = struct.unpack_from("<3H", data, fr + (f * tracks + k) * 6)
            o = _track(out, h)
            o["t"].append((f * fdur, vecs[ti])); o["s"].append((f * fdur, vecs[si])); o["r"].append((f * fdur, quats[ri]))
    return out, (frames - 1) * fdur


def read_anm_v4(data):
    r = R(data, 12)
    r.u("4I")
    tracks, frames = r.u("ii")
    fdur = r.u("f")
    _tr, _asset, _time, vec, quat, fr = [o + 12 for o in r.u("6i")]
    vecs = [struct.unpack_from("<3f", data, vec + i * 12) for i in range((quat - vec) // 12)]
    quats = [struct.unpack_from("<4f", data, quat + i * 16) for i in range((fr - quat) // 16)]
    out = {}
    for f in range(frames):
        for k in range(tracks):
            h, ti, si, ri, _ = struct.unpack_from("<IHHHH", data, fr + (f * tracks + k) * 12)
            o = _track(out, h)
            o["t"].append((f * fdur, vecs[ti])); o["s"].append((f * fdur, vecs[si])); o["r"].append((f * fdur, quats[ri]))
    return out, (frames - 1) * fdur


def read_anm_v3(data):
    r = R(data, 12)
    r.u("I")
    tracks, frames, fps = r.u("III")
    out = {}
    for _ in range(tracks):
        name = data[r.p:r.p + 32].split(b"\0")[0].decode(); r.p += 32
        r.u("I")
        o = _track(out, elf_hash(name))
        for f in range(frames):
            q = r.u("4f"); t = r.u("3f")
            o["r"].append((f / fps, q)); o["t"].append((f / fps, t))
    return out, (frames - 1) / fps


def read_canm(data):
    r = R(data, 12)
    r.u("3I")
    jcount, fcount, _jumps = r.u("iii")
    duration, _fps = r.u("ff")
    r.u("6f")
    tmin, tmax, smin, smax = r.u("3f"), r.u("3f"), r.u("3f"), r.u("3f")
    fr, _jc, jh = [o + 12 for o in r.u("3i")]
    hashes = struct.unpack_from("<%dI" % jcount, data, jh)
    out = {}

    def vec(raw, lo, hi):
        return tuple(lo[i] + (hi[i] - lo[i]) * (raw[i] / 65535.0) for i in range(3))
    for i in range(fcount):
        p = fr + i * 10
        key, jt = struct.unpack_from("<HH", data, p)
        o = _track(out, hashes[jt & 0x3FFF])
        tm, kind, val = key / 65535.0 * duration, jt >> 14, data[p + 4:p + 10]
        if kind == 0:
            o["r"].append((tm, quat48(val)))
        elif kind == 1:
            o["t"].append((tm, vec(struct.unpack("<3H", val), tmin, tmax)))
        else:
            o["s"].append((tm, vec(struct.unpack("<3H", val), smin, smax)))
    for o in out.values():
        for k in o:
            o[k].sort(key=lambda x: x[0])
    return out, duration


def sample(keys, tm, quat=False):
    if not keys:
        return None
    if tm <= keys[0][0]:
        return keys[0][1]
    for i in range(1, len(keys)):
        if keys[i][0] >= tm:
            a, b = keys[i - 1], keys[i]
            k = (tm - a[0]) / ((b[0] - a[0]) or 1)
            if quat:
                return tuple(slerp(a[1], b[1], k))
            return tuple(a[1][j] + (b[1][j] - a[1][j]) * k for j in range(3))
    return keys[-1][1]


def binds(skl):
    g = []
    for j in skl["joints"]:
        if skl.get("legacy"):
            g.append(j["gm"])
        else:
            local = trs(j["t"], j["r"], j["s"])
            g.append(local if j["parent"] < 0 else g[j["parent"]] @ local)
    return g


def bake(skl, anim, duration, fps=FPS):
    js = skl["joints"]
    bind = binds(skl)
    inv = [np.linalg.inv(b) for b in bind]
    rest = []
    for i, j in enumerate(js):
        if skl.get("legacy"):
            rest.append(np.linalg.inv(bind[j["parent"]]) @ bind[i] if j["parent"] >= 0 else bind[i])
        else:
            rest.append(trs(j["t"], j["r"], j["s"]))
    n = max(1, int(round(duration * fps)))
    frames = []
    for f in range(n):
        tm = f / fps
        g = []
        for i, j in enumerate(js):
            tr = anim.get(elf_hash(j["name"]))
            local = rest[i]
            if tr:
                rt = rest[i]
                t = sample(tr["t"], tm) or tuple(rt[:3, 3])
                q = sample(tr["r"], tm, True)
                s = sample(tr["s"], tm) or (1, 1, 1)
                if q is not None:
                    local = trs(t, q, s)
            g.append(local if j["parent"] < 0 else g[j["parent"]] @ local)
        frames.append([(g[ji] @ inv[ji])[:3, :] for ji in skl["influences"]])
    return np.array(frames, dtype=np.float32)


# 롤 .tex → RGBA 그림. 밉맵은 작은 것부터 큰 것 순서로 들어 있고, 큰 밉맵은 빠져 있을 수 있다(나중에 받는 것).
# 그래서 들어 있는 것 중 가장 큰 밉맵을 쓴다. CommunityDragon 이 안 될 때(522) 로컬 WAD 에서 텍스처를 읽는 데 쓴다
TEX_FMT = {10: ("bcn", 1, 8), 12: ("bcn", 3, 16), 20: ("raw", "BGRA", 4)}


def decode_tex(b):
    if b[:4] != b"TEX\0":
        return Image.open(io.BytesIO(b)).convert("RGBA")     # .dds 등은 PIL 이 읽는다
    W, H = struct.unpack("<HH", b[4:8])
    fmt, flags = b[9], b[11]
    if fmt not in TEX_FMT:
        raise ValueError("모르는 텍스처 형식 %d" % fmt)
    dec, arg, unit = TEX_FMT[fmt]
    size = (lambda w, h: max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * unit) if dec == "bcn" else (lambda w, h: w * h * unit)
    data = b[12:]
    levels = [(max(1, W >> i), max(1, H >> i)) for i in range(32) if (W >> i) or (H >> i)] if flags & 1 else [(W, H)]
    # 작은 밉맵부터 더해 가다 파일 길이와 맞는 단계가 들어 있는 가장 큰 밉맵
    total, best = 0, None
    for w, h in reversed(levels):
        total += size(w, h)
        if total == len(data):
            best = (w, h)
    if best is None:
        best = levels[0]
    w, h = best
    raw = data[len(data) - size(w, h):]
    if dec == "bcn":
        return Image.frombytes("RGBA", (w, h), raw, "bcn", arg)
    return Image.frombytes("RGBA", (w, h), raw, "raw", arg)


_WADS = {}


def local_file(path, wad_dir=r"C:\Riot Games\League of Legends\Game\DATA\FINAL\Champions"):
    """롤 파일 경로 → 바이트(경로의 챔피언 WAD 에서, 없으면 None)"""
    m = re.match(r"(?:assets|data)/characters/([^/]+)/", path.lower())
    if not m:
        return None
    champ = m.group(1)
    names = {f.lower(): f for f in os.listdir(wad_dir)}
    # 아지르 병사처럼 다른 챔피언 WAD 에 든 것(azirsoldier → azir) 은 이름 앞부분이 맞는 WAD 를 찾는다
    cands = [names[k] for k in sorted(names, key=len, reverse=True)
             if k.endswith(".wad.client") and champ.startswith(k[:-len(".wad.client")])]
    for f in cands:
        if f not in _WADS:
            _WADS[f] = Wad(os.path.join(wad_dir, f))
        if _WADS[f].has(path):
            return _WADS[f].read(path)
    return None


# ── 챔피언 하나 ──
def get_bytes(path, tries=5):
    # 기본 User-Agent 는 CommunityDragon 이 403 으로 막는다. 연달아 받으면 가끔 연결을 끊어서 쉬었다가 다시 받는다
    req = urllib.request.Request(CDRAGON + path, headers={"User-Agent": "tiergg-champ-models/1.0"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError:
            raise
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def get_json(path):
    return json.loads(get_bytes(path))


def fnv1a(name):
    h = 0x811C9DC5
    for ch in name.lower().encode():
        h = ((h ^ ch) * 0x01000193) & 0xFFFFFFFF
    return h


def png_path(tex):
    return "game/" + tex.lower().replace(".tex", ".png").replace(".dds", ".png")


def material_texture(skin, name):
    """재질(StaticMaterialDef) 이름 → 기본 색 텍스처 경로(Diffuse_Texture). 없으면 None"""
    if not name:
        return None
    mat = skin.get(name) or next((v for v in skin.values() if isinstance(v, dict) and v.get("name") == name), None)
    if not isinstance(mat, dict):
        return None
    samplers = mat.get("samplerValues") or []
    for s in samplers:
        if str(s.get("samplerName") or s.get("textureName")).lower() in ("diffuse_texture", "diffuse", "main_texture"):
            return s.get("texturePath") or s.get("textureName")
    return next((s.get("texturePath") for s in samplers if "_tx_cm" in str(s.get("texturePath")).lower()), None)


def clip_path(clips, name, depth=0):
    """클립 이름(또는 "{해시}") 을 따라가 실제 .anm 경로를 찾는다. 이어 붙이기(Sequencer) 는 마지막의 반복 부분,
    겹치기(Parallel) 는 더하기가 아닌 첫 것, 고르기(Selector) 는 첫 후보를 쓴다."""
    if depth > 6 or not name:
        return None
    v = clips.get(name)
    if v is None and name.startswith("{"):
        h = int(name[1:-1], 16)
        v = next((c for k, c in clips.items() if fnv1a(k) == h or k == name), None)
    if not v:
        return None
    kind = v.get("__type")
    if kind == "AtomicClipData":
        return (v.get("mAnimationResourceData") or {}).get("mAnimationFilePath")
    names = v.get("mClipNameList") or [x.get("mClipName") for x in v.get("mSelectorPairDataList") or []]
    if kind == "SequencerClipData":
        # 같은 클립을 절반 넘게 되풀이하는 것(요네 Idle1 = Idle1_Base ×3 → 칼집에 넣기) 은 되풀이하는 그 클립이 본 동작
        # [(시작,) 본 동작, 고르기(가끔 나오는 변형들)] 은 고르기 바로 앞의 본 동작(아리 Idle1_Base = idle1 → Idle_Var2 …)
        rep = [n for n in names if names.count(n) > 1 and names.count(n) * 2 > len(names)]
        rep.sort(key=lambda n: -names.count(n))
        last = clips.get(names[-1]) if names else None
        if last is None and names and str(names[-1]).startswith("{"):
            h = int(names[-1][1:-1], 16)
            last = next((c for k, c in clips.items() if fnv1a(k) == h), None)
        main = names[-2:-1] if len(names) > 1 and (last or {}).get("__type") == "SelectorClipData" else []
        # 그 앞 것이 넘어가는 동작(…_in·…_to_…) 이면 본 동작이 아니다
        if main and re.search(r"(_in\d*|_to_?\w+)\.anm$", str(clip_path(clips, main[0], depth + 1)).lower()):
            main = []
        names = rep[:1] + main + list(reversed(names))
    elif kind == "ConditionBoolClipData":
        # 대개 "귀환 중이면" 같은 조건이라 거짓 쪽(보통 동작) 을 먼저
        names = [v.get("mFalseConditionClipName"), v.get("mTrueConditionClipName")]
    elif kind == "ConditionFloatClipData":
        # 이동 속도 구간마다 다른 동작(느린·빠른 달리기). 연습장 이동 속도(335) 에 맞는 구간을 먼저
        pairs = sorted(v.get("mConditionFloatPairDataList") or [], key=lambda x: x.get("mValue", 0))
        fit = [x for x in pairs if x.get("mValue", 0) <= 335]
        order = (fit[-1:] + pairs) if fit else pairs
        names = [x.get("mClipName") for x in order]
    elif kind == "ParametricClipData":
        # 이동 방향에 따라 앞·뒤·옆 동작을 섞는다(우르곳). 앞으로 가는 것(Fwd, 또는 값이 0 에 가장 가까운 것) 을 먼저
        pairs = v.get("mParametricPairDataList") or []
        pairs = sorted(pairs, key=lambda x: (0 if "fwd" in str(x.get("mClipName")).lower() else 1, abs(x.get("mValue", 0))))
        names = [x.get("mClipName") for x in pairs]
    for n in names:
        if "additive" in str(n).lower():
            continue
        path = clip_path(clips, n, depth + 1)
        if path:
            return path
    return None


def pick_name(clips, names, word, avoid=("to", "haste", "fast", "homeguard", "var", "turn", "spell", "attack", "_in_", "out", "additive")):
    """클립 이름 우선순위로 찾고, 없으면 word 로 시작하는 단순한 이름 중 하나 → 그 클립 이름(.anm 이 있는 것)."""
    for n in names:
        for k in clips:
            if k.lower() == n.lower() and clip_path(clips, k):
                return k
    cands = sorted(k for k in clips if k.lower().lstrip("raw_").startswith(word)
                   and not any(a in k.lower() for a in avoid))
    return next((k for k in cands if clip_path(clips, k)), None)


def pick_clip(clips, names, word, **kw):
    k = pick_name(clips, names, word, **kw)
    return clip_path(clips, k) if k else None


def clip_chain(clips, name, depth=0):
    """clip_path 가 따라가는 클립 이름들(위에서 아래로). 섞기 표(mBlendDataTable) 는 이 중 어느 이름으로든 적혀 있다"""
    if depth > 6 or not name:
        return []
    v = clips.get(name)
    if v is None and name.startswith("{"):
        h = int(name[1:-1], 16)
        name, v = next(((k, c) for k, c in clips.items() if fnv1a(k) == h or k == name), (name, None))
    if not v:
        return []
    if v.get("__type") == "AtomicClipData":
        return [name]
    want = clip_path(clips, name)
    names = v.get("mClipNameList") or [x.get("mClipName") for x in v.get("mSelectorPairDataList") or []]
    names += [v.get("mFalseConditionClipName"), v.get("mTrueConditionClipName")]
    names += [x.get("mClipName") for x in (v.get("mConditionFloatPairDataList") or []) + (v.get("mParametricPairDataList") or [])]
    for n in names:
        if n and clip_path(clips, n) == want:
            return [name] + clip_chain(clips, n, depth + 1)
    return [name]


def clip_hash(name):
    return int(name[1:-1], 16) if name.startswith("{") else fnv1a(name)


TRANS_MAX = 1.0
# 멈춤·걷기 전환이 아닌 것: 귀환 뒤 빠른 달리기(homeguard)·칼집(요네)·스킬 자세(우디르 W·볼리베어 Q)·돌기·옛·전투 자세(모데카이저)
NOT_LOCO = re.compile(r"homeguard|sheath|spell|turn|old_|battle")


def transition(graph, clips, src, dst):
    """src 클립에서 dst 클립으로 넘어갈 때 롤이 끼워 넣는 전환 클립(TransitionClipBlendData) 의 .anm 경로. 없으면 None.
    섞기 표의 키는 (앞 클립 해시 << 32) | 뒤 클립 해시"""
    table = graph.get("mBlendDataTable") or {}
    keys = {}
    for k, v in table.items():
        k = str(k)
        k = int(k[1:-1], 16) if k.startswith("{") else int(k, 0)
        keys[k] = v
    for a in clip_chain(clips, src):
        for b in clip_chain(clips, dst):
            v = keys.get((clip_hash(a) << 32) | clip_hash(b))
            if v and v.get("__type") == "TransitionClipBlendData" and v.get("mClipName"):
                path = clip_path(clips, v["mClipName"])
                if path and not NOT_LOCO.search(path.lower()):
                    return path
    # 표에 없으면 파일 이름으로(요네 idle01_torun01 은 이동 쪽 고르기 안에서 쓰인다)
    a, b = ("run|walk", "idle") if "idle" in dst.lower() else ("idle", "run|walk")
    pat = re.compile(r"(^|_)(%s)\d*_?to_?(%s)\d*(_var01)?\.anm$" % (a, b))
    for c in clips.values():
        path = (c.get("mAnimationResourceData") or {}).get("mAnimationFilePath") if c.get("__type") == "AtomicClipData" else None
        if path and pat.search(path.lower().split("/")[-1]) and not NOT_LOCO.search(path.lower()):
            return path
    return None


# 카이팅 연습(static/dodge.js 의 KITE·CHASERS) 의 평타 동작. 내 원거리 딜러는 평타 두 가지를 번갈아,
# 쫓아오는 근접 챔피언은 평타와 죽는 동작까지. 카이사 Attack1 은 방향별 고르기라 앞(_0) 을 먼저
KITE = {"ezreal", "caitlyn", "jinx", "vayne", "ashe", "kaisa", "lucian", "tristana", "missfortune", "sivir", "twitch",
        "xayah", "varus", "kogmaw", "corki"}
CHASERS = {"garen", "darius", "olaf", "renekton", "warwick"}
KITE_CLIPS = {"attack1": ["Attack1_0", "Attack1"], "attack2": ["Attack2_0", "Attack2"]}
CHASER_CLIPS = {**KITE_CLIPS, "death": ["Death"]}


# 다른 챔피언 WAD 에 든 캐릭터(아지르 병사 → Azir.wad.client)
SUB_WAD = {"azirsoldier": "azir"}
# 따로 굽는 소환물(내 챔피언 스킬이 세우는 것): 굽는 동작 이름 → 롤 클립
EXTRA_CLIPS_SUMMON = {"azirsoldier": {"spawn": ["Spawn"], "attack": ["Attack1_BASE"]}}


def bin_json(w, path):
    """롤 .bin → dict. CommunityDragon(.bin.json) 이 안 되면(522 등) 로컬 WAD 를 직접 읽는다"""
    try:
        return get_json("game/" + path + ".json")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError):
        import lolbin
        d, _links = lolbin.Bin().parse(w.read(path))
        return dict(d)


def anim_fps(name):
    return FPS if name in SLOW_ANIMS else FAST_FPS


# 롤 애니메이션 그래프에서 굽는 동작들을 골라 굽는다: {이름: 프레임별 뼈 행렬}
def bake_anims(w, key, sk, skl, spells):
    anims = {}
    graph = sk.get("skinAnimationProperties", {}).get("animationGraphData")
    agraph = bin_json(w, graph.lower().replace("characters/", "data/characters/", 1) + ".bin") if graph else {}
    g = next((v for v in agraph.values() if isinstance(v, dict) and "mClipDataMap" in v), {})
    clips = g.get("mClipDataMap", {})
    idle = pick_name(clips, ["Idle_Base", "Idle1", "Idle", "Idle_In", "Idle01", "Idle1_Base", "RAW_Idle1"], "idle")
    run = pick_name(clips, ["Run_Normal", "Run", "Run_Base", "Run_In", "Run1", "RAW_Run1", "RAW_Run"], "run")
    want = {"idle": clip_path(clips, idle) if idle else None, "run": clip_path(clips, run) if run else None}
    # 멈출 때·걷기 시작할 때 롤이 끼워 넣는 전환 동작(아리 Idle_In, 요네 walk01_toidle·idle01_torun01). 없으면 섞기만
    if idle and run:
        want["toidle"] = transition(g, clips, run, idle)
        want["torun"] = transition(g, clips, idle, run)
    for n in spells:
        want["spell%d" % n] = pick_clip(clips, SPELL_CLIPS.get((key, n), []) + ["Spell%d" % n, "Spell%d_0" % n, "Spell%d_Base" % n], "spell%d" % n,
                                        avoid=("to", "run", "idle", "exit", "out"))
    kite = CHASER_CLIPS if key in CHASERS else KITE_CLIPS if key in KITE else {}
    for name, names in {**EXTRA_CLIPS.get(key, {}), **EXTRA_CLIPS_SUMMON.get(key, {}), **kite}.items():
        want[name] = pick_clip(clips, names, name)
    for name, path in want.items():
        # 로컬 bin 은 파일 경로 대신 해시("{...}") 를 준다
        h = int(path[1:-1], 16) if path and path.startswith("{") else w.key(path) if path else None
        if h in w.entries:
            a, dur = read_anm(w.read_hash(h))
            fps = anim_fps(name)
            # 멈춤·걷기 전환은 앞 TRANS_MAX 초만(아리 Idle_In 은 2.3초. 그 뒤는 서 있기로 섞여 넘어가고 파일이 커지지 않게)
            if name in ("toidle", "torun"):
                dur = min(dur, TRANS_MAX)
            anims[name] = bake(skl, a, max(dur, 1 / fps), fps)
    return anims


def write_anims(buf, anims):
    for name, fr in anims.items():
        buf.write(name.encode().ljust(12, b"\0"))
        buf.write(struct.pack("<fI", anim_fps(name), len(fr)))
        buf.write(fr.astype("<f2").tobytes())
        if buf.tell() % 4:
            buf.write(b"\0" * (4 - buf.tell() % 4))


# 동작만 다시 굽는다: 이미 있는 .bin 의 정점·UV 와 텍스처(.webp) 는 그대로 두고 뒤의 동작 부분만 바꾼다
# (텍스처를 다시 받으면 CommunityDragon 상태에 따라 칸 나눔이 바뀔 수 있어서)
def rebake_anims(key, wad_dir, spells):
    wads = [f for f in os.listdir(wad_dir) if f.lower() == SUB_WAD.get(key, key) + ".wad.client"]
    if not wads:
        raise FileNotFoundError("WAD 없음")
    if not os.path.exists(os.path.join(OUT, key + ".bin")):
        raise FileNotFoundError("모델이 아직 없다 — --anims 없이 통째로 구울 것")
    w = Wad(os.path.join(wad_dir, wads[0]))
    skin = bin_json(w, "data/characters/%s/skins/skin0.bin" % key)
    sk = next(v for v in skin.values() if isinstance(v, dict) and "skinMeshProperties" in v)
    skl = read_skl(w.read(sk["skinMeshProperties"]["skeleton"]))
    path = os.path.join(OUT, key + ".bin")
    old = open(path, "rb").read()
    V, I, B = struct.unpack_from("<3I", old, 8)
    if B != len(skl["influences"]):
        raise ValueError("뼈 수가 다르다(%d != %d) — 모델을 통째로 다시 구울 것" % (B, len(skl["influences"])))
    head = 32 + V * 12 + V * 4 + V * 4 + V * 4 + I * 2
    head += (4 - head % 4) % 4
    anims = bake_anims(w, key, sk, skl, spells)
    buf = io.BytesIO()
    buf.write(old[:head])
    buf.getbuffer()[20:24] = struct.pack("<I", len(anims))
    write_anims(buf, anims)
    with open(path, "wb") as f:
        f.write(buf.getvalue())
    return list(anims)


def build(key, wad_dir, spells):
    wads = [f for f in os.listdir(wad_dir) if f.lower() == SUB_WAD.get(key, key) + ".wad.client"]
    if not wads:
        raise FileNotFoundError("WAD 없음")
    w = Wad(os.path.join(wad_dir, wads[0]))
    skin = bin_json(w, "data/characters/%s/skins/skin0.bin" % key)
    sk = next(v for v in skin.values() if isinstance(v, dict) and "skinMeshProperties" in v)
    mesh = sk["skinMeshProperties"]
    skn = read_skn(w.read(mesh["simpleSkin"]))
    skl = read_skl(w.read(mesh["skeleton"]))
    scale = float(mesh.get("skinScale", 1.0))
    hidden = set(str(mesh.get("initialSubmeshToHide", "")).lower().replace(",", " ").split())
    idx = np.concatenate([skn["idx"][s["istart"]:s["istart"] + s["icount"]] for s in skn["subs"]
                          if s["name"].lower() not in hidden])

    anims = bake_anims(w, key, sk, skl, spells)

    tex_path = mesh.get("texture")
    local_png = None
    if tex_path and tex_path.startswith("{"):
        # 경로 대신 해시만 있다(로컬 bin): WAD 에서 그 해시의 .tex 를 바로 푼다
        off = io.BytesIO()
        decode_tex(w.read_hash(int(tex_path[1:-1], 16))).save(off, "PNG")
        tex_path, local_png = "local:" + key, off.getvalue()
    elif tex_path:
        tex_path = png_path(tex_path)
    else:
        # 재질(material) 에만 텍스처가 있는 챔피언(이블린 등): 스킨 폴더에서 기본 색 텍스처(*_tx_cm.png) 를 찾는다
        folder = "game/" + os.path.dirname(mesh["simpleSkin"].lower()) + "/"
        pngs = re.findall(r'href="([^"/]+\.png)"', get_bytes(folder).decode("utf-8", "replace"))
        skip = ("loadscreen", "shade", "mask", "scroll", "_ult", "glow", "_fx", "particle")
        names = [n for n in pngs if not any(k in n.lower() for k in skip) and ("tx" in n.lower() or "_cm" in n.lower())]
        if not names:
            raise FileNotFoundError("텍스처 없음")
        names.sort(key=lambda n: (0 if n.lower().endswith("_tx_cm.png") else 1, len(n)))
        tex_path = folder + names[0]

    # 부품(submesh) 마다 텍스처가 다를 수 있다(모르가나 날개, 무기 등). 화면은 텍스처 하나만 쓰므로
    # 부품 텍스처들을 한 장(아틀라스) 에 칸으로 붙이고, 그 부품 정점의 UV 를 자기 칸으로 옮긴다
    uv = skn["uv"].copy()
    sub_tex = {}
    for o in mesh.get("materialOverride") or []:
        p = o.get("texture") or material_texture(skin, o.get("material") or o.get("Material"))
        if o.get("submesh") and p:
            sub_tex[o["submesh"].lower()] = png_path(p)
    tiles, data = [tex_path], {tex_path: local_png or get_bytes(tex_path)}
    for s in skn["subs"]:
        if s["name"].lower() in hidden:
            continue
        p = sub_tex.get(s["name"].lower(), tex_path)
        if p not in tiles:
            try:
                data[p] = get_bytes(p)      # 못 받는 텍스처(이펙트용 등) 는 몸 텍스처로 둔다
            except (urllib.error.HTTPError, OSError):
                continue
            tiles.append(p)
        s["tile"] = tiles.index(p)
    cols = 1 if len(tiles) == 1 else 2 if len(tiles) <= 4 else 4
    rows = 1 if len(tiles) == 1 else 1 if len(tiles) == 2 else 2 if len(tiles) <= 8 else 4
    if len(tiles) > cols * rows:
        tiles, cols, rows = tiles[:16], 4, 4
    tile = TEX_SIZE if cols <= 2 else TEX_SIZE // 2
    atlas = Image.new("RGBA", (tile * cols, tile * rows))
    for i, p in enumerate(tiles):
        img = Image.open(io.BytesIO(data[p])).convert("RGBA").resize((tile, tile), Image.LANCZOS)
        atlas.paste(img, ((i % cols) * tile, (i // cols) * tile))
    if len(tiles) > 1:
        # 칸 가장자리에서 옆 칸 색이 번지지 않게 반 텍셀 안쪽으로
        pad = 0.5 / tile
        for s in skn["subs"]:
            i = s.get("tile", 0)
            if i >= len(tiles):
                i = 0
            v = slice(s["vstart"], s["vstart"] + s["vcount"])
            u0 = np.clip(skn["uv"][v], 0, 1) * (1 - 2 * pad) + pad
            uv[v, 0] = (i % cols + u0[:, 0]) / cols
            uv[v, 1] = (i // cols + u0[:, 1]) / rows
    atlas.save(os.path.join(OUT, key + ".webp"), "WEBP", quality=82)

    V, B = len(skn["pos"]), len(skl["influences"])
    # 체력바를 띄울 높이: 머리 관절(바인드 자세) 이 있으면 그 높이 + 여유, 없으면 정점 높이의 95%(정점 85% 보다는 높게).
    # 정점 최대 높이는 쓰레쉬 등불 같은 무기가 섞여 너무 높다
    bind = binds(skl)
    heads = [bind[i][1, 3] for i, j in enumerate(skl["joints"]) if j["name"].lower() in ("head", "c_head", "head_jnt", "c_head_jnt")]
    body = float(np.percentile(skn["pos"][:, 1], 85))       # 초가스처럼 웅크린 체형은 머리보다 등이 높다
    height = max(float(max(heads)) + 35 if heads else float(np.percentile(skn["pos"][:, 1], 95)), body) * scale
    # 합을 255 로: 반올림 오차는 가장 큰 가중치에서 맞춘다. uint8 로 더하면 넘쳐서(0 + -1 → 255)
    # 가중치 0 이던 뼈가 통째로 붙어 애니메이션 때 정점이 튀어 나간다(말파이트 등 뒤 가시)
    w8 = np.clip(np.round(skn["weights"] * 255), 0, 255).astype(np.int32)
    big = w8.argmax(1)
    w8[np.arange(len(w8)), big] += 255 - w8.sum(1)
    w8 = np.clip(w8, 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    buf.write(b"LMDL" + struct.pack("<I", 1))
    buf.write(struct.pack("<IIIIff", V, len(idx), B, len(anims), height, scale))
    buf.write(skn["pos"].astype("<f4").tobytes())
    buf.write(np.clip(np.round(uv * 65535), 0, 65535).astype("<u2").tobytes())
    buf.write(skn["bones"].astype(np.uint8).tobytes())
    buf.write(w8.tobytes())
    buf.write(idx.astype("<u2").tobytes())
    if buf.tell() % 4:
        buf.write(b"\0" * (4 - buf.tell() % 4))
    write_anims(buf, anims)
    with open(os.path.join(OUT, key + ".bin"), "wb") as f:
        f.write(buf.getvalue())
    return {"h": round(height, 1), "anims": list(anims)}


def file_version(key):
    """모델 파일(.bin·.webp) 내용의 짧은 해시. 화면은 이 값으로 브라우저에 저장해 둔 모델이 옛것인지 안다"""
    h = xxhash.xxh64()
    for ext in (".bin", ".webp"):
        with open(os.path.join(OUT, key + ext), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:8]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("champions", nargs="*", help="챔피언 영문 이름(소문자). 비우면 연습장 챔피언")
    ap.add_argument("--all", action="store_true", help="모든 챔피언")
    ap.add_argument("--mobility", action="store_true", help="내 챔피언으로 고르는 챔피언(MOBILITY, PASSIVE, GUARD, SHIELD, MORE)")
    ap.add_argument("--kite", action="store_true", help="카이팅 연습 챔피언(KITE, CHASERS)")
    ap.add_argument("--game", default=r"C:\Riot Games\League of Legends", help="롤 설치 폴더")
    ap.add_argument("--anims", action="store_true", help="동작만 다시 굽는다(정점·텍스처·체력바 높이는 그대로)")
    a = ap.parse_args()
    wad_dir = os.path.join(a.game, "Game", "DATA", "FINAL", "Champions")
    os.makedirs(OUT, exist_ok=True)
    if a.all:
        # 이벤트용 항목(jade_ahri 처럼 밑줄이 든 것) 은 챔피언이 아니라서 뺀다
        keys = sorted(str(c["alias"]).lower() for c in get_json(
            "plugins/rcp-be-lol-game-data/global/default/v1/champion-summary.json") if 0 < c["id"] < 10000 and "_" not in str(c["alias"]))
    elif a.kite:
        keys = sorted(KITE | CHASERS)
    elif a.mobility:
        keys = sorted(set(MOBILITY) | set(PASSIVE) | set(GUARD) | set(SHIELD) | set(MORE) | set(NEW21))
    else:
        keys = [k.lower() for k in a.champions] or sorted(CASTERS)
    index_path = os.path.join(OUT, "index.json")
    index = json.load(open(index_path, encoding="utf-8")) if os.path.exists(index_path) else {}
    for k in keys:
        try:
            # 체력바 높이(h) 는 손으로 고친 챔피언이 있다(커밋 bf8d43a). 다시 만들어도 있던 값은 지킨다(새로 재려면 그 h 를 지운다)
            old_h = index.get(k, {}).get("h")
            spells = sorted(set(CASTERS.get(k, [])) | ({MOBILITY[k]} if k in MOBILITY else set()) | set(PASSIVE.get(k, [])) | set(GUARD.get(k, [])) | set(SHIELD.get(k, [])) | set(MORE.get(k, [])) | set(NEW21.get(k, [])))
            if a.anims:
                index.setdefault(k, {})["anims"] = rebake_anims(k, wad_dir, spells)
                index[k]["v"] = file_version(k)
                print(k, index[k], flush=True)
                continue
            index[k] = build(k, wad_dir, spells)
            if old_h is not None:
                index[k]["h"] = old_h
            index[k]["v"] = file_version(k)
            print(k, index[k], flush=True)
        except Exception as e:      # 한 챔피언이 안 돼도 나머지는 만든다
            print(k, "실패:", e, file=sys.stderr, flush=True)
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(index.items())), f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
