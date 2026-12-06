import os
import re
import json
import time
import uuid
import shutil
import asyncio
import hashlib
import tempfile

import streamlit as st
import google.generativeai as genai
import edge_tts
import PIL.Image
from PIL import ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from moviepy.editor import (  # butuh moviepy 1.x (pin: moviepy==1.0.3)
    VideoFileClip,
    AudioFileClip,
    CompositeAudioClip,
    CompositeVideoClip,
    concatenate_videoclips,
    afx,
)

# moviepy 1.0.3 masih memakai PIL.Image.ANTIALIAS yang sudah dihapus di Pillow 10+ (dipakai saat resize)
if not hasattr(PIL.Image, "ANTIALIAS"):
    PIL.Image.ANTIALIAS = PIL.Image.LANCZOS

# set_page_config WAJIB jadi perintah Streamlit pertama
st.set_page_config(page_title="Zar's Video Automator Pro", layout="wide")

# --- 1. KEAMANAN API KEY (STREAMLIT SECRETS) ---
if "GEMINI_API_KEY" in st.secrets:
    genai.configure(api_key=st.secrets["GEMINI_API_KEY"])
else:
    st.error("❌ API Key tidak ditemukan! Masukkan GEMINI_API_KEY di menu Settings > Secrets pada Streamlit Cloud.")
    st.stop()

MODEL = "gemini-3-flash-preview"
# perkiraan kecepatan bicara TTS (kata per detik) per bahasa
KATA_PER_DETIK = {"Bahasa Inggris": 2.6}
KATA_PER_DETIK_DEFAULT = 2.3

# Mode kerja aplikasi
MODE_AUTO = "⚡ Otomatis 1 Video (Scene 1–5 langsung jadi video full)"
MODE_PER_SCENE = "🧩 Per Scene (upload video tiap scene)"
DURASI_MIN_AUTO = 10.0  # video untuk mode otomatis minimal 10 detik
PEMBAGIAN = ["🤖 AI tentukan sesuai isi video", "📏 Bagi rata 5 bagian"]


def mode_auto():
    return st.session_state.get("mode_app", MODE_AUTO) == MODE_AUTO


# Suara Edge TTS per bahasa narasi; pilihan suara otomatis menyesuaikan bahasa yang dipilih
VOICE_MAP = {
    "Bahasa Indonesia": {
        "Pria (Ardi)": "id-ID-ArdiNeural",
        "Wanita (Gadis)": "id-ID-GadisNeural",
    },
    "Bahasa Inggris": {
        "Pria US – Andrew (hangat, natural)": "en-US-AndrewNeural",
        "Pria US – Guy (energik, gaya YouTuber)": "en-US-GuyNeural",
        "Pria US – Christopher (tegas, deep)": "en-US-ChristopherNeural",
        "Wanita US – Ava (ekspresif)": "en-US-AvaNeural",
        "Wanita US – Jenny (ramah)": "en-US-JennyNeural",
        "Pria UK – Ryan (British)": "en-GB-RyanNeural",
        "Wanita UK – Sonia (British)": "en-GB-SoniaNeural",
    },
    "Bahasa Sunda": {
        "Pria (Jajang)": "su-ID-JajangNeural",
        "Wanita (Tuti)": "su-ID-TutiNeural",
    },
    "Bahasa Jawa": {
        "Pria (Dimas)": "jv-ID-DimasNeural",
        "Wanita (Siti)": "jv-ID-SitiNeural",
    },
}

# =================== NICHE & SCENE ===================
# Struktur 5 scene tetap sama (s1..s5) untuk semua niche, isi/tugasnya yang berbeda.
# mode "narasi" = satu narasi utuh; mode "segmen" = narasi dipecah per momen (detik) agar sinkron dengan gerakan
SCENE_IDS = ["s1", "s2", "s3", "s4", "s5"]
SCENE_UMUM = {
    "s1": ("Opening", "narasi",
           "Buka dengan HOOK kuat di kalimat pertama (pertanyaan, fakta menarik, atau janji manfaat) yang sesuai "
           "dengan isi video; jangan diawali salam panjang. Perkenalkan topik/subjek utama yang terlihat. Sapa "
           "penonton/channel singkat di akhir bila diminta di instruksi tambahan."),
    "s2": ("Overview", "narasi",
           "Gambarkan gambaran umum subjek yang terlihat: tampilan, suasana, konteks, dan hal pertama yang menarik "
           "perhatian. Hanya sebut yang benar-benar terlihat."),
    "s3": ("Detail", "narasi",
           "Bahas detail yang terlihat jelas, termasuk kelebihan dan kekurangan secara jujur. Boleh selipkan satu "
           "fakta unik singkat bila yakin benar. JANGAN mengarang detail yang tidak tampak."),
    "s4": ("Action", "segmen",
           "Narasikan momen/aksi di video sesuai urutan waktunya. Kalimat pendek dan hidup; biarkan visual "
           "berbicara. Setiap segmen harus jatuh tepat di detik momen itu terjadi."),
    "s5": ("Closing", "narasi",
           "Tutup dengan rangkuman/kesimpulan dari scene sebelumnya, beri penilaian atau pesan utama bila relevan. "
           "Akhiri dengan pertanyaan spesifik ke penonton dan ajakan like/subscribe singkat."),
}

NICHE_OTOMATIS = "🤖 Otomatis (AI deteksi dari video)"
NICHE_BEBAS = "✍️ Bebas (tulis peran/niche sendiri)"

# persona = peran narator; seo = deskripsi niche untuk SEO; contoh = placeholder kolom info
# scenes = override (judul, tugas) per scene; scene yang tidak diisi memakai SCENE_UMUM
PRESETS = {
    NICHE_OTOMATIS: {"persona": None, "seo": None, "contoh": "Contoh: nama produk/tempat/orang, harga, lokasi",
                     "scenes": {}},
    NICHE_BEBAS: {"persona": None, "seo": None, "contoh": "Info apa pun tentang subjek video", "scenes": {}},
    "Diecast / Mainan Koleksi": {
        "persona": "YouTuber reviewer diecast (umumnya skala 1:64) untuk penonton global",
        "seo": "diecast (Hot Wheels, Matchbox, Mini GT, Tarmac Works, Inno64, Pop Race, Kaido House, Tomica, Majorette, dsb.)",
        "contoh": "Contoh: Mini GT #612 Nissan Skyline GT-R R34 V-Spec II, 1:64, harga Rp150.000",
        "scenes": {
            "s1": ("Opening",
                   "Buka dengan HOOK kuat di kalimat pertama, jangan diawali salam panjang. Pilih satu hook yang paling "
                   "cocok dengan yang terlihat: (a) kelangkaan/chase (Super Treasure Hunt, chase, limited) HANYA bila "
                   "jelas terlihat atau disebut di info; (b) pertanyaan/perbandingan, mis. apakah casting ini layak "
                   "dibeli atau lebih baik dari brand lain; (c) cerita singkat mobil aslinya (legenda JDM, mobil balap, "
                   "mobil film). Lalu sebut brand, nama mobil, dan skala bila diketahui. Sapa penonton/channel singkat "
                   "di akhir bila diminta di instruksi tambahan."),
            "s2": ("Exterior Review",
                   "Ulas eksterior seperti kolektor diecast: kemasan (blister/box, artwork kartu, kondisi kartu) bila "
                   "terlihat; akurasi bentuk dan proporsi dibanding mobil asli; kualitas cat; tampo/livery (rapi atau "
                   "miring); lampu (dicat atau lensa); kaca; velg dan ban (ban karet/Real Riders adalah nilai plus). "
                   "Pakai istilah kolektor (casting, tampo, carded) secara wajar. Hanya sebut yang terlihat."),
            "s3": ("Detail Review",
                   "Bahas detail yang terlihat jelas: interior, baseplate (logam/plastik, tulisan di bawah), spion, "
                   "emblem, grille, knalpot, bagian yang bisa dibuka. Sebut juga kekurangan/QC dengan jujur bila tampak "
                   "(tampo miring, cat meleber, velg bengkok). Boleh selipkan satu fakta unik singkat tentang "
                   "casting/mobil aslinya bila yakin benar. JANGAN mengarang detail yang tidak tampak."),
            "s4": ("Action",
                   "Narasikan aksi mobil sesuai urutan waktunya (rolling di diorama/trek, berbelok, berhenti, putaran "
                   "360°, slow motion, close-up bergerak). Kalimat pendek dan sinematik; biarkan visual berbicara. "
                   "Setiap segmen harus jatuh tepat di detik gerakan itu terjadi."),
            "s5": ("Closing",
                   "Tutup dengan verdict: rangkum kelebihan dan kekurangan utama, beri rating singkat (mis. 8/10 atau "
                   "'worth it'/'skip') beserta alasan nilai/harga bila diketahui. Akhiri dengan pertanyaan spesifik ke "
                   "penonton (mis. punya versi warna apa, mobil apa yang direview berikutnya) dan ajakan like/subscribe."),
        },
    },
    "Kuliner / Review Makanan": {
        "persona": "food vlogger yang jujur dan menggugah selera",
        "seo": "kuliner / food review / street food",
        "contoh": "Contoh: Mie Ayam Pak Kumis, Jl. Dago Bandung, Rp18.000, rasa gurih manis",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK yang bikin lapar atau penasaran (mis. antrean panjang, porsi jumbo, "
                              "harga murah) sesuai yang terlihat. Sebut nama makanan/tempat bila diketahui."),
            "s2": ("Tempat & Penyajian", "Gambarkan tempat, suasana, cara penyajian, porsi, dan harga bila diketahui. "
                                         "Hanya sebut yang terlihat atau ada di info pengguna."),
            "s3": ("Rasa & Detail", "Gambarkan makanan dari yang terlihat: tekstur, warna, uap, lelehan, isian. Untuk "
                                    "RASA pakai info dari pengguna; jangan mengarang rasa spesifik yang tidak disebut."),
            "s4": ("Momen Makan", "Narasikan momen di video sesuai urutan waktunya (mengaduk, menyuap, close-up, "
                                  "reaksi). Kalimat pendek dan menggugah. Setiap segmen tepat di detik momen itu."),
            "s5": ("Verdict", "Tutup dengan verdict: kelebihan, kekurangan, rating singkat, worth it dengan harganya "
                              "atau tidak, lokasi bila diketahui. Akhiri dengan pertanyaan ke penonton dan ajakan "
                              "like/subscribe."),
        },
    },
    "Travel / Wisata": {
        "persona": "travel vlogger yang informatif dan sinematik",
        "seo": "travel / wisata / destinasi",
        "contoh": "Contoh: Kawah Putih Ciwidey, tiket Rp30.000, buka 07.00–17.00",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK tentang keindahan atau keunikan destinasi yang terlihat. Sebut nama "
                              "tempat bila diketahui."),
            "s2": ("Suasana & Pemandangan", "Gambarkan pemandangan, cuaca, keramaian, dan suasana yang terlihat."),
            "s3": ("Info & Tips", "Bahas fasilitas, akses, biaya, jam buka, dan tips praktis. Gunakan info dari "
                                  "pengguna; jangan mengarang harga/jam yang tidak disebut."),
            "s4": ("Perjalanan", "Narasikan perjalanan/momen di video sesuai urutan waktunya. Kalimat pendek dan "
                                 "sinematik. Setiap segmen tepat di detik momen itu."),
            "s5": ("Closing", "Tutup dengan rekomendasi: cocok untuk siapa, waktu terbaik berkunjung, kesan utama. "
                              "Akhiri dengan pertanyaan ke penonton dan ajakan like/subscribe."),
        },
    },
    "Gadget / Unboxing Elektronik": {
        "persona": "reviewer gadget yang jelas dan objektif",
        "seo": "gadget / tech review / unboxing",
        "contoh": "Contoh: Redmi Note 15 Pro 8/256, harga Rp4.299.000",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK (mis. 'HP 4 jutaan tapi kameranya…?') sesuai yang terlihat. Sebut "
                              "merek dan nama produk bila terbaca/diketahui."),
            "s2": ("Unboxing & Desain", "Bahas kemasan, isi box, desain, material, dan build quality yang terlihat."),
            "s3": ("Fitur & Spesifikasi", "Bahas fitur dan spesifikasi HANYA yang terlihat di layar/kemasan atau ada di "
                                          "info pengguna. Sebut kekurangan dengan jujur."),
            "s4": ("Demo Penggunaan", "Narasikan demo di video sesuai urutan waktunya (menyalakan, mencoba fitur, "
                                      "close-up). Kalimat pendek. Setiap segmen tepat di detik momen itu."),
            "s5": ("Verdict", "Tutup dengan verdict: kelebihan, kekurangan, cocok untuk siapa, worth it atau tidak. "
                              "Akhiri dengan pertanyaan ke penonton dan ajakan like/subscribe."),
        },
    },
    "Fashion & Beauty": {
        "persona": "content creator fashion & beauty yang ramah dan jujur",
        "seo": "fashion / beauty / skincare / makeup / OOTD",
        "contoh": "Contoh: Kemeja linen brand X ukuran L, Rp249.000",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK sesuai produk/look yang terlihat. Sebut merek/produk bila diketahui."),
            "s2": ("Look & Material", "Bahas tampilan, warna, bahan/tekstur, dan kemasan yang terlihat."),
            "s3": ("Detail & Cara Pakai", "Bahas detail, cara pakai/padu padan, kelebihan dan kekurangan yang tampak. "
                                          "Jangan mengarang klaim manfaat yang tidak disebut."),
            "s4": ("Try-on / Aplikasi", "Narasikan proses try-on/aplikasi sesuai urutan waktunya. Kalimat pendek. "
                                        "Setiap segmen tepat di detik momen itu."),
            "s5": ("Closing", "Tutup dengan kesan akhir, rating, cocok untuk siapa. Akhiri dengan pertanyaan ke "
                              "penonton dan ajakan like/subscribe."),
        },
    },
    "Otomotif (Mobil/Motor)": {
        "persona": "reviewer otomotif yang lugas dan berpengetahuan",
        "seo": "otomotif / review mobil / review motor",
        "contoh": "Contoh: Honda PCX 160 2026, harga OTR Rp33 juta",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK sesuai kendaraan yang terlihat. Sebut merek/model bila diketahui."),
            "s2": ("Eksterior", "Bahas desain luar, lampu, velg, warna, dan kesan pertama yang terlihat."),
            "s3": ("Interior & Fitur", "Bahas interior, dashboard, fitur yang terlihat, kelebihan dan kekurangan. "
                                       "Spesifikasi mesin hanya bila ada di info pengguna."),
            "s4": ("Test Drive", "Narasikan aksi di video (jalan, menikung, akselerasi) sesuai urutan waktunya. "
                                 "Kalimat pendek dan sinematik. Setiap segmen tepat di detik momen itu."),
            "s5": ("Verdict", "Tutup dengan verdict dan rating, cocok untuk siapa. Akhiri dengan pertanyaan ke "
                              "penonton dan ajakan like/subscribe."),
        },
    },
    "Tutorial / DIY / Edukasi": {
        "persona": "kreator tutorial yang jelas, runtut, dan mudah diikuti",
        "seo": "tutorial / DIY / how-to / edukasi",
        "contoh": "Contoh: cara membuat rak dinding dari kayu palet",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK berupa masalah yang diselesaikan atau hasil akhir yang akan dicapai."),
            "s2": ("Alat & Bahan", "Sebutkan alat, bahan, atau konsep dasar yang terlihat dan dibutuhkan."),
            "s3": ("Langkah Penting", "Jelaskan langkah atau poin kunci yang terlihat, termasuk kesalahan umum yang "
                                      "perlu dihindari."),
            "s4": ("Proses", "Narasikan proses di video sesuai urutan waktunya sebagai instruksi singkat. Setiap "
                             "segmen tepat di detik langkah itu terjadi."),
            "s5": ("Hasil & Kesimpulan", "Tunjukkan hasil akhir, rangkum langkahnya, beri tips tambahan. Akhiri "
                                         "dengan pertanyaan ke penonton dan ajakan like/subscribe."),
        },
    },
    "Properti / Interior": {
        "persona": "host house tour / review properti yang informatif",
        "seo": "properti / house tour / desain interior",
        "contoh": "Contoh: rumah 2 lantai LT 120 m², Bandung Timur, Rp1,2 M",
        "scenes": {
            "s1": ("Opening", "Buka dengan HOOK tentang keunggulan properti/ruangan yang terlihat."),
            "s2": ("Tampak Luar & Suasana", "Bahas fasad, lingkungan, dan kesan pertama yang terlihat."),
            "s3": ("Ruangan & Detail", "Bahas tata ruang, material, pencahayaan, dan detail interior yang terlihat. "
                                       "Luas/harga hanya bila ada di info pengguna."),
            "s4": ("House Tour", "Narasikan perpindahan antar ruangan sesuai urutan waktunya. Setiap segmen tepat "
                                 "di detik momen itu."),
            "s5": ("Closing", "Tutup dengan kesimpulan, cocok untuk siapa, dan ajakan menghubungi/berkomentar serta "
                              "like/subscribe."),
        },
    },
}


def kunci_tugas(niche, sid):
    return f"tugas_{re.sub(r'[^0-9a-zA-Z]+', '_', niche)}_{sid}"


def bangun_scenes(niche, pakai_editan=True):
    preset = PRESETS[niche]
    hasil = []
    for i, sid in enumerate(SCENE_IDS, 1):
        judul, mode, tugas = SCENE_UMUM[sid]
        if sid in preset["scenes"]:
            judul, tugas = preset["scenes"][sid]
        if pakai_editan:
            tugas = st.session_state.get(kunci_tugas(niche, sid), tugas)
        hasil.append({"id": sid, "judul": f"Scene {i} – {judul}", "mode": mode, "tugas": tugas})
    return hasil


SCENES = bangun_scenes(list(PRESETS)[0], pakai_editan=False)  # diganti di bagian UI sesuai niche terpilih
SCENE_BY_ID = {s["id"]: s for s in SCENES}


# --- STATE & FOLDER KERJA (per sesi, agar pengguna tidak saling menimpa file) ---
def folder_kerja():
    if "workdir" not in st.session_state or not os.path.isdir(st.session_state.workdir):
        st.session_state.workdir = tempfile.mkdtemp(prefix="zar_")
    return st.session_state.workdir


def data_scene(sid):
    if "scenes" not in st.session_state:
        st.session_state.scenes = {}
    return st.session_state.scenes.setdefault(sid, {})


def auto_state():
    """State mode Otomatis 1 Video (terpisah dari data per scene)."""
    if "auto" not in st.session_state:
        st.session_state.auto = {}
    return st.session_state.auto


# --- VIDEO ---
def load_clip(path):
    """Buka video dan samakan ukuran dengan frame yang benar-benar didekode
    (mengatasi metadata rotasi video HP tanpa merusak/menarik gambar)."""
    clip = VideoFileClip(path)
    h, w = clip.get_frame(0).shape[:2]
    if (w, h) != tuple(clip.size):
        clip.size = (w, h)
    clip.rotation = 0
    return clip


def info_video(path):
    clip = load_clip(path)
    w, h = clip.size
    info = {"lebar": w, "tinggi": h, "fps": clip.fps, "durasi": clip.duration,
            "tipe": "Portrait (Tegak)" if h > w else "Landscape (Mendatar)"}
    clip.close()
    return info


# --- GEMINI ---
def upload_ke_gemini(path):
    f = genai.upload_file(path=path)
    while f.state.name == "PROCESSING":
        time.sleep(2)
        f = genai.get_file(f.name)
    if f.state.name == "FAILED":
        raise RuntimeError("Gemini gagal memproses video.")
    return f


def deteksi_topik(file_gemini):
    """Mode Otomatis: AI menebak isi, niche, dan persona narator dari video."""
    prompt = """Tonton video ini dan identifikasi isinya. Keluarkan HANYA JSON:
{"topik": "...", "subjek": "...", "niche": "...", "persona": "...", "kata_kunci": ["..."]}
- topik: ringkasan 1 kalimat isi video
- subjek: objek/orang/tempat utama (sebut merek/nama HANYA bila terbaca jelas di video)
- niche: kategori konten YouTube yang paling cocok (mis. kuliner, travel, gadget, otomotif, diecast,
  fashion, beauty, tutorial, gaming, olahraga, hewan peliharaan, vlog harian)
- persona: peran kreator yang paling cocok membawakan video ini, mis. "food vlogger", "reviewer gadget"
- kata_kunci: 5-10 kata kunci pencarian YouTube yang relevan
Isi dengan Bahasa Indonesia."""
    model = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})
    data = json.loads(model.generate_content([file_gemini, prompt]).text)
    if not isinstance(data, dict):
        return {}
    return {k: data.get(k) for k in ("topik", "subjek", "niche", "persona", "kata_kunci")}


def konteks_niche(cfg):
    """Kembalikan (persona narator, niche untuk SEO, konteks tambahan)."""
    niche = cfg["niche"]
    if niche == NICHE_OTOMATIS:
        t = st.session_state.get("topik") or {}
        kk = ", ".join(t.get("kata_kunci") or [])
        ekstra = (f"Hasil analisis isi video (dari AI): topik = {t.get('topik') or '-'}; "
                  f"subjek = {t.get('subjek') or '-'}; kata kunci = {kk or '-'}.")
        return (t.get("persona") or "content creator YouTube"), (t.get("niche") or "umum"), ekstra
    if niche == NICHE_BEBAS:
        peran = cfg["peran_bebas"].strip() or "content creator YouTube"
        return peran, peran, ""
    p = PRESETS[niche]
    return p["persona"], p["seo"], ""


def ringkasan_cerita_sebelumnya(sid):
    baris = []
    for s in SCENES:
        if s["id"] == sid:
            break
        seg = data_scene(s["id"]).get("segmen")
        if seg:
            baris.append(f"- {s['judul']}: " + " ".join(x["teks"] for x in seg))
    return "\n".join(baris) or "(belum ada, ini bagian awal cerita)"


def buat_narasi(scene, video_path, durasi, cfg):
    kps = KATA_PER_DETIK.get(cfg["bahasa"], KATA_PER_DETIK_DEFAULT)
    maks_kata = max(5, int(durasi * kps))
    if scene["mode"] == "segmen":
        format_output = (
            'Keluarkan HANYA JSON array: [{"mulai": <detik, angka>, "teks": "<narasi>"}]. '
            f'"mulai" = detik saat momen yang dinarasikan terjadi (0 sampai {durasi:.1f}). '
            f"Tiap segmen pendek (maks 12 kata), urut waktu, total maks {maks_kata} kata."
        )
    else:
        format_output = f"HANYA output teks narasi tanpa judul, label, atau tanda kutip. Maksimal {maks_kata} kata."

    f = upload_ke_gemini(video_path)
    try:
        # Mode Otomatis: deteksi topik sekali (dari video pertama yang diproses), dipakai semua scene
        if cfg["niche"] == NICHE_OTOMATIS and not st.session_state.get("topik"):
            try:
                st.session_state.topik = deteksi_topik(f)
            except Exception:
                st.session_state.topik = None

        persona, niche_seo, ekstra = konteks_niche(cfg)
        prompt = f"""Kamu adalah {persona} di YouTube.
Niche konten: {niche_seo}. Nuansa video: {cfg['kategori']}.
{ekstra}
Info dari pengguna tentang subjek video (anggap benar, pakai bila relevan): {cfg['info'] or '-'}
Video ini adalah bagian: {scene['judul']}.
Tugas bagian ini: {scene['tugas']}
Bahasa: {cfg['bahasa']}. Gaya bicara: {cfg['gaya']}. Durasi klip: {durasi:.1f} detik.
Instruksi tambahan dari pengguna: {cfg['instruksi'] or '-'}
Aturan umum: hanya ceritakan hal yang terlihat di video atau ada di info pengguna; jangan mengarang merek,
harga, angka, atau klaim yang tidak didukung.

Cerita di scene sebelumnya (lanjutkan alurnya dengan mulus, jangan mengulang kalimat yang sama):
{ringkasan_cerita_sebelumnya(scene['id'])}

{format_output}"""

        if scene["mode"] == "segmen":
            model = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})
        else:
            model = genai.GenerativeModel(MODEL)
        resp = model.generate_content([f, prompt])
    finally:
        try:
            genai.delete_file(f.name)  # jangan biarkan file menumpuk di akun Gemini
        except Exception:
            pass

    if scene["mode"] != "segmen":
        teks = resp.text.replace('"', "").strip()
        return [{"mulai": 0.0, "teks": teks}]

    data = json.loads(resp.text)
    if isinstance(data, dict):  # kadang dibungkus {"segmen": [...]}
        data = next((v for v in data.values() if isinstance(v, list)), [])
    segmen = []
    for x in data:
        try:
            mulai = min(max(float(x["mulai"]), 0.0), durasi)
            teks = str(x["teks"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if teks:
            segmen.append({"mulai": mulai, "teks": teks})
    return sorted(segmen, key=lambda s: s["mulai"])


# --- MODE OTOMATIS 1 VIDEO: BAGI SCENE + NASKAH SEKALIGUS ---
def jarak_min_scene(durasi):
    # ≥10 detik per scene bila videonya cukup panjang (syarat chapters YouTube)
    return min(10.0, durasi / 6)


def normalisasi_batas(batas, durasi, n=len(SCENE_IDS)):
    """Pastikan n detik-mulai scene valid: mulai 0, naik, tiap scene minimal jarak_min. Gagal → bagi rata."""
    rata = [round(durasi * i / n, 1) for i in range(n)]
    try:
        b = [float(x) for x in batas][:n]
    except (TypeError, ValueError):
        return rata
    if len(b) != n:
        return rata
    jm = jarak_min_scene(durasi)
    b[0] = 0.0
    for i in range(1, n):
        b[i] = min(max(b[i], b[i - 1] + jm), durasi - jm * (n - i))
    if any(b[i] <= b[i - 1] for i in range(1, n)):
        return rata
    return [round(x, 1) for x in b]


def batas_ke_rentang(batas, durasi):
    return [(batas[i], batas[i + 1] if i + 1 < len(batas) else durasi) for i in range(len(batas))]


def bersihkan_segmen(items, a, b, mode):
    """Rapikan output AI untuk satu scene: waktu absolut di dalam [a, b]."""
    if isinstance(items, dict):
        items = next((v for v in items.values() if isinstance(v, list)), [items])
    if isinstance(items, str):
        items = [{"mulai": a, "teks": items}]
    mentah = []
    for x in items or []:
        try:
            if isinstance(x, str):
                mulai, teks = a, x.strip()
            else:
                mulai, teks = float(x.get("mulai", a)), str(x["teks"]).strip()
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if teks:
            mentah.append([mulai, teks])
    # bila AI memakai detik relatif (semua di bawah awal scene), geser ke detik absolut
    if a > 0 and mentah and all(m < a for m, _ in mentah):
        for m in mentah:
            m[0] += a
    hasil = sorted(({"mulai": min(max(m, a), b), "teks": t} for m, t in mentah), key=lambda s: s["mulai"])
    if mode != "segmen" and hasil:
        hasil = [{"mulai": a, "teks": " ".join(h["teks"] for h in hasil).replace('"', "")}]
    return hasil


def analisis_auto(video_path, durasi, cfg, bagi_ai=True):
    """Satu upload ke Gemini: (1) tentukan batas 5 scene, (2) tulis naskah semua scene sekaligus.
    Kembalikan (batas, {sid: [segmen dengan detik absolut]})."""
    kps = KATA_PER_DETIK.get(cfg["bahasa"], KATA_PER_DETIK_DEFAULT)
    f = upload_ke_gemini(video_path)
    try:
        if cfg["niche"] == NICHE_OTOMATIS and not st.session_state.get("topik"):
            try:
                st.session_state.topik = deteksi_topik(f)
            except Exception:
                st.session_state.topik = None
        persona, niche_seo, ekstra = konteks_niche(cfg)
        model_json = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})

        # 1) pembagian scene
        batas = []
        if bagi_ai:
            jm = jarak_min_scene(durasi)
            daftar = "\n".join(f"- {s['id']} ({s['judul']}): {s['tugas']}" for s in SCENES)
            prompt_batas = f"""Kamu adalah editor video YouTube untuk niche: {niche_seo}.
Video ini berdurasi {durasi:.1f} detik dan akan dijadikan SATU video yang dibagi menjadi 5 scene berurutan
(tidak tumpang tindih, urutan waktu video tidak diubah).
{ekstra}
Tugas tiap scene:
{daftar}

Tentukan detik MULAI tiap scene agar isi visual pada rentangnya paling cocok dengan tugas scene tersebut.
Momen aksi/gerakan/proses paling hidup sebaiknya masuk scene 4. Scene 1 selalu mulai di 0.
Tiap scene minimal {jm:.1f} detik. Usahakan potongan jatuh di pergantian shot/momen, bukan di tengah gerakan.
Keluarkan HANYA JSON: {{"mulai": [0, <detik scene 2>, <detik scene 3>, <detik scene 4>, <detik scene 5>]}}"""
            try:
                data = json.loads(model_json.generate_content([f, prompt_batas]).text)
                if isinstance(data, dict):
                    data = next((v for v in data.values() if isinstance(v, list)), [])
                batas = data
            except Exception:
                batas = []
        batas = normalisasi_batas(batas, durasi)
        rentang = batas_ke_rentang(batas, durasi)

        # 2) naskah semua scene dalam satu panggilan agar alurnya nyambung
        blok = []
        for s, (a, b) in zip(SCENES, rentang):
            maks = max(5, int((b - a) * kps))
            if s["mode"] == "segmen":
                fmt = (f'array [{{"mulai": <detik absolut {a:.1f}–{b:.1f}>, "teks": "..."}}], tiap segmen '
                       f"maks 12 kata, urut waktu, jatuh tepat di detik momennya, total maks {maks} kata")
            else:
                fmt = (f'array berisi TEPAT 1 item {{"mulai": {a:.1f}, "teks": "<narasi utuh>"}}, '
                       f"maks {maks} kata, tanpa judul/label")
            blok.append(f"### {s['id']} – {s['judul']} (detik {a:.1f} sampai {b:.1f})\n"
                        f"Tugas: {s['tugas']}\nFormat: {fmt}")
        prompt = f"""Kamu adalah {persona} di YouTube.
Niche konten: {niche_seo}. Nuansa video: {cfg['kategori']}.
{ekstra}
Info dari pengguna tentang subjek video (anggap benar, pakai bila relevan): {cfg['info'] or '-'}
Bahasa: {cfg['bahasa']}. Gaya bicara: {cfg['gaya']}.
Instruksi tambahan dari pengguna: {cfg['instruksi'] or '-'}
Aturan umum: hanya ceritakan hal yang terlihat di video atau ada di info pengguna; jangan mengarang merek,
harga, angka, atau klaim yang tidak didukung.

Video ini SATU video utuh ({durasi:.1f} detik) yang dibagi menjadi 5 scene berurutan di bawah. Tulis narasi
tiap scene HANYA berdasarkan isi video pada rentang detiknya. Buat alur cerita nyambung dari scene 1 sampai 5
tanpa mengulang kalimat. Semua nilai "mulai" adalah detik ABSOLUT di video utuh.

{chr(10).join(blok)}

Keluarkan HANYA JSON object: {{"s1": [...], "s2": [...], "s3": [...], "s4": [...], "s5": [...]}}"""
        resp = model_json.generate_content([f, prompt])
    finally:
        try:
            genai.delete_file(f.name)
        except Exception:
            pass

    data = json.loads(resp.text)
    if isinstance(data, dict) and "s1" not in data:  # kadang dibungkus {"scenes": {...}}
        data = next((v for v in data.values() if isinstance(v, dict)), data)
    if not isinstance(data, dict):
        data = {}
    hasil = {s["id"]: bersihkan_segmen(data.get(s["id"]), a, b, s["mode"]) for s, (a, b) in zip(SCENES, rentang)}
    return batas, hasil


# --- JUDUL, DESKRIPSI & TAG (seluruh video) ---
BATAS_TAG = 480  # YouTube membatasi total tag ±500 karakter


def gabung_naskah_auto(A):
    naskah = A.get("naskah") or {}
    return "\n\n".join(f"[{s['judul']}]\n{naskah[s['id']].strip()}"
                       for s in SCENES if naskah.get(s["id"], "").strip())


def scene_selesai(sid):
    if mode_auto():
        return bool((auto_state().get("naskah") or {}).get(sid, "").strip())
    return bool(data_scene(sid).get("selesai"))


def naskah_semua_scene():
    if mode_auto():
        return gabung_naskah_auto(auto_state())
    bagian = []
    for s in SCENES:
        d = data_scene(s["id"])
        if d.get("selesai") and d.get("naskah", "").strip():
            bagian.append(f"[{s['judul']}]\n{d['naskah'].strip()}")
    return "\n\n".join(bagian)


def rapikan_tag(tags):
    hasil, total, lihat = [], 0, set()
    for t in tags:
        t = str(t).strip().lstrip("#").replace(",", " ")
        if not t or t.lower() in lihat:
            continue
        tambah = len(t) + (1 if hasil else 0)
        if total + tambah > BATAS_TAG:
            break
        hasil.append(t)
        lihat.add(t.lower())
        total += tambah
    return hasil


def teks_chapters():
    vf = auto_state().get("full") if mode_auto() else st.session_state.get("video_full")
    if not vf or not os.path.exists(vf.get("path", "")):
        return ""
    return "\n".join(f"{format_waktu(t)} {j}" for t, j in vf["chapters"])


def buat_metadata(cfg, bahasa_meta):
    _, niche_seo, ekstra = konteks_niche(cfg)
    chapters = teks_chapters()
    if chapters:
        aturan_chapters = ('bagian "Chapters" dengan timestamp PERSIS berikut (boleh terjemahkan/perindah '
                           f"nama bagiannya, jangan ubah waktunya):\n{chapters}\n ")
    else:
        aturan_chapters = '"Chapters" dengan perkiraan timestamp per scene dimulai 0:00, '
    prompt = f"""Kamu adalah pakar SEO YouTube untuk niche: {niche_seo}.
Buat metadata untuk SATU video utuh berdasarkan naskah semua scene di bawah.
Bahasa metadata: {bahasa_meta}. Nuansa video: {cfg['kategori']}.
{ekstra}
Info subjek dari pengguna: {cfg['info'] or '-'}
Instruksi tambahan pengguna: {cfg['instruksi'] or '-'}

Naskah video:
{naskah_semua_scene()}

Aturan:
- Jangan mengarang merek, nama produk/tempat, harga, angka, atau klaim yang tidak ada di naskah/info.
- Judul: maks 70 karakter, kata kunci utama (subjek utama + kata kunci niche) di depan, ditambah hook
  yang cocok dengan niche (mis. "Review", "Worth It?", "Wajib Coba!", "Tutorial", "Hidden Gem").
  Beri 3 pilihan berbeda gaya.
- Deskripsi: 2 kalimat pembuka berisi kata kunci (tampil di pencarian), lalu ringkasan isi, bagian
  {aturan_chapters}pertanyaan ajakan komentar, dan ajakan subscribe. Tanpa link palsu.
- Tag: 15–25 tag, campuran spesifik (subjek/merek/nama) dan umum (kata kunci niche).
- Hashtag: 3–5 untuk ditaruh di deskripsi.
- "terjemahan_id": terjemahan Bahasa Indonesia dari judul dan deskripsi agar pemilik channel paham isinya
  (bila metadata sudah berbahasa Indonesia, isi dengan teks yang sama).

Keluarkan HANYA JSON:
{{"judul": ["...", "...", "..."], "deskripsi": "...", "tags": ["..."], "hashtag": ["#..."],
  "terjemahan_id": {{"judul": ["...", "...", "..."], "deskripsi": "..."}}}}"""
    model = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})
    data = json.loads(model.generate_content(prompt).text)
    judul = [str(j).strip() for j in data.get("judul", []) if str(j).strip()]
    hashtag = ["#" + str(h).strip().lstrip("#").replace(" ", "") for h in data.get("hashtag", []) if str(h).strip()]
    deskripsi = str(data.get("deskripsi", "")).strip()
    if hashtag and not any(h in deskripsi for h in hashtag):
        deskripsi += "\n\n" + " ".join(hashtag)
    tr = data.get("terjemahan_id") or {}
    if not isinstance(tr, dict):
        tr = {}
    return {"judul": judul, "deskripsi": deskripsi, "tags": rapikan_tag(data.get("tags", [])), "hashtag": hashtag,
            "tr_judul": [str(j).strip() for j in tr.get("judul", [])], "tr_deskripsi": str(tr.get("deskripsi", "")).strip(),
            "bahasa": bahasa_meta}


# --- THUMBNAIL (dibuat per judul, HANYA saat tombol Create diklik) ---
THUMB_W, THUMB_H = 1280, 720  # ukuran standar thumbnail YouTube (16:9)
JUMLAH_FRAME = 12
FONT_KANDIDAT = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "thumbnail.ttf"),  # font sendiri (opsional)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def font_tebal(ukuran):
    for p in FONT_KANDIDAT:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, ukuran)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=ukuran)  # Pillow ≥10.1
    except TypeError:
        return ImageFont.load_default()


def sumber_video_thumbnail():
    """[(path video asli, tanda file)] yang dipakai untuk mengambil gambar thumbnail."""
    if mode_auto():
        A = auto_state()
        return [(A["video"], A.get("tanda"))] if A.get("video") and os.path.exists(A["video"]) else []
    hasil = []
    for s in SCENES:
        d = data_scene(s["id"])
        if d.get("selesai") and os.path.exists(d.get("video", "")):
            hasil.append((d["video"], d.get("tanda")))
    return hasil


def ambil_frame_kandidat():
    """Ambil ±12 gambar merata dari video (di-cache per sesi sampai videonya berubah)."""
    sumber = sumber_video_thumbnail()
    if not sumber:
        raise RuntimeError("Belum ada video yang selesai diproses untuk diambil gambarnya.")
    tanda = json.dumps(sumber)
    cache = st.session_state.get("thumb_frames")
    if cache and cache["tanda"] == tanda and all(os.path.exists(p) for p in cache["paths"]):
        return cache["paths"]
    per_video = max(2, -(-JUMLAH_FRAME // len(sumber)))
    paths = []
    for path, _ in sumber:
        clip = load_clip(path)
        try:
            d = clip.duration
            for k in range(per_video):
                t = min(max(0.0, d * (k + 0.5) / per_video), max(0.0, d - 0.1))
                img = PIL.Image.fromarray(clip.get_frame(t)).convert("RGB")
                out = os.path.join(folder_kerja(), f"frame_{uuid.uuid4().hex[:8]}.jpg")
                img.save(out, quality=92)
                paths.append(out)
        finally:
            clip.close()
    st.session_state.thumb_frames = {"tanda": tanda, "paths": paths}
    return paths


def rapikan_desain(data, n_frame, judul):
    data = data if isinstance(data, dict) else {}
    try:
        idx = min(max(int(data.get("gambar", 0)), 0), n_frame - 1)
    except (TypeError, ValueError):
        idx = 0
    teks = str(data.get("teks") or "").strip().strip('"') or " ".join(judul.split()[:4])
    warna = str(data.get("warna") or "").strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", warna):
        warna = "#FFD400"
    posisi = "kanan" if str(data.get("posisi", "")).lower().startswith("kanan") else "kiri"
    return {"gaya": "simpel", "gambar": idx, "teks": teks, "sorot": str(data.get("sorot") or "").strip(),
            "posisi": posisi, "warna": warna.upper()}


def rancang_thumbnail(judul, frames, cfg):
    """AI memilih gambar terbaik + teks pendek, warna aksen, dan sisi teks untuk satu judul."""
    _, niche_seo, ekstra = konteks_niche(cfg)
    isi = []
    for i, p in enumerate(frames):
        im = PIL.Image.open(p).convert("RGB")
        im.thumbnail((640, 640))
        isi += [f"Gambar #{i}:", im]
    prompt = f"""Kamu adalah desainer thumbnail YouTube untuk niche: {niche_seo}.
Judul video: "{judul}"
{ekstra}
Info subjek dari pengguna: {cfg['info'] or '-'}
Di atas ada {len(frames)} gambar kandidat (nomor 0 sampai {len(frames) - 1}) yang diambil dari video.
1. Pilih SATU gambar paling menarik untuk judul ini: subjek utama terlihat jelas, tajam (tidak blur),
   komposisi bagus, paling bikin orang ingin klik.
2. Buat teks thumbnail 2–5 kata: singkat, bikin penasaran, mendukung judul tapi JANGAN menyalin judul utuh.
   Bahasa sama dengan judul. Jangan mengarang angka, harga, atau klaim yang tidak ada di judul/info.
3. "sorot": satu kata dari teks yang paling penting untuk diberi warna aksen.
4. "posisi": sisi teks, "kiri" atau "kanan", pilih sisi yang TIDAK menutupi subjek utama di gambar itu.
5. "warna": warna aksen hex yang kontras dan cocok dengan gambar (mis. #FFD400, #FF3B30, #00E5FF).
Keluarkan HANYA JSON: {{"gambar": <nomor>, "teks": "...", "sorot": "...", "posisi": "kiri", "warna": "#FFD400"}}"""
    model = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})
    data = json.loads(model.generate_content(isi + [prompt]).text)
    if isinstance(data, list) and data:
        data = data[0]
    return rapikan_desain(data, len(frames), judul)


def _kanvas(img, posisi):
    """Bentuk gambar 1280x720. Video tegak/kotak: latar blur + gambar utuh di sisi seberang teks."""
    W, H = THUMB_W, THUMB_H
    w, h = img.size
    if w / h >= 1.2:
        return ImageOps.fit(img, (W, H), method=PIL.Image.LANCZOS)
    bg = ImageOps.fit(img, (W, H), method=PIL.Image.LANCZOS).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    fg = img.copy()
    fg.thumbnail((int(W * 0.5), H - 40), PIL.Image.LANCZOS)
    fw, fh = fg.size
    x = W - fw - 60 if posisi == "kiri" else 60
    bg.paste(fg, (x, (H - fh) // 2))
    return bg


def _bungkus(draw, kata, font, lebar_maks):
    baris, kini = [], []
    for k in kata:
        coba = kini + [k]
        if kini and draw.textlength(" ".join(coba), font=font) > lebar_maks:
            baris.append(kini)
            kini = [k]
        else:
            kini = coba
    if kini:
        baris.append(kini)
    return baris


def render_thumbnail(img, desain):
    W, H = THUMB_W, THUMB_H
    posisi = desain["posisi"]
    kanvas = _kanvas(img.convert("RGB"), posisi)
    kanvas = ImageEnhance.Color(kanvas).enhance(1.25)
    kanvas = ImageEnhance.Contrast(kanvas).enhance(1.1)
    kanvas = ImageEnhance.Sharpness(kanvas).enhance(1.3)

    # gradasi gelap di sisi teks agar tulisan selalu terbaca
    gradasi = PIL.Image.new("L", (W, 1))
    lebar_grad = int(W * 0.7)
    for x in range(W):
        jarak = x if posisi == "kiri" else W - 1 - x
        gradasi.putpixel((x, 0), int(210 * max(0.0, 1 - jarak / lebar_grad) ** 1.4))
    gradasi = gradasi.resize((W, H))
    kanvas = PIL.Image.composite(PIL.Image.new("RGB", (W, H), (0, 0, 0)), kanvas, gradasi)

    draw = ImageDraw.Draw(kanvas)
    kata = desain["teks"].upper().split()
    sorot = re.sub(r"\W", "", desain.get("sorot", "").upper())
    lebar_maks, tinggi_maks, margin = int(W * 0.56), int(H * 0.82), 60
    ukuran = 60
    for u in range(170, 59, -6):  # cari ukuran huruf terbesar yang muat (maks 3 baris)
        f = font_tebal(u)
        b = _bungkus(draw, kata, f, lebar_maks)
        if len(b) <= 3 and len(b) * u * 1.08 <= tinggi_maks and \
                all(draw.textlength(" ".join(x), font=f) <= lebar_maks for x in b):
            ukuran = u
            break
    font = font_tebal(ukuran)
    baris = _bungkus(draw, kata, font, lebar_maks)
    tinggi_baris = int(ukuran * 1.08)
    y = (H - tinggi_baris * len(baris)) // 2
    tebal_garis = max(4, ukuran // 14)
    spasi = draw.textlength(" ", font=font)
    for bar in baris:
        lebar = draw.textlength(" ".join(bar), font=font)
        x = margin if posisi == "kiri" else W - margin - lebar
        for k in bar:
            warna = desain["warna"] if sorot and re.sub(r"\W", "", k) == sorot else "#FFFFFF"
            draw.text((x + 6, y + 6), k, font=font, fill=(0, 0, 0))  # bayangan
            draw.text((x, y), k, font=font, fill=warna, stroke_width=tebal_garis, stroke_fill=(0, 0, 0))
            x += draw.textlength(k, font=font) + spasi
        y += tinggi_baris

    out = os.path.join(folder_kerja(), f"thumbnail_{uuid.uuid4().hex[:6]}.jpg")
    kanvas.save(out, quality=92)  # JPEG 1280x720 jauh di bawah batas 2 MB YouTube
    return out


# ---------- GAYA PRO: before→after, inset miring, panah melengkung, headline miring, filmstrip ----------
GAYA_PRO = "🔥 Pro (headline miring, inset BEFORE, panah, filmstrip)"
GAYA_SIMPEL = "🅰️ Simpel (teks besar + gambar)"
GAYA_THUMB = [GAYA_PRO, GAYA_SIMPEL]
MIRING = 0.18  # kemiringan huruf ala italic


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _idx(v, n, boleh_kosong=False):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return -1 if boleh_kosong else 0
    if boleh_kosong and v < 0:
        return -1
    return min(max(v, 0), n - 1)


def rapikan_desain_pro(data, n_frame, judul):
    data = data if isinstance(data, dict) else {}
    utama = _idx(data.get("gambar_utama", data.get("gambar", 0)), n_frame)
    before = _idx(data.get("gambar_before", -1), n_frame, boleh_kosong=True)
    if before == utama:
        before = -1
    film = data.get("filmstrip") or []
    if isinstance(film, str):
        film = re.findall(r"\d+", film)
    film_bersih = []
    for f in film:
        f = _idx(f, n_frame)
        if f not in film_bersih and f != utama:
            film_bersih.append(f)
    warna = str(data.get("warna") or "").strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", warna):
        warna = "#FFB800"
    headline = str(data.get("headline") or data.get("teks") or "").strip().strip('"')
    return {
        "gaya": "pro", "gambar_utama": utama, "gambar_before": before, "filmstrip": film_bersih[:3],
        "headline": headline or " ".join(judul.split()[:3]),
        "sorot": str(data.get("sorot") or "").strip(),
        "label_inset": str(data.get("label_inset") or "").strip()[:18],
        "judul_bawah": str(data.get("judul_bawah") or "").strip()[:40],
        "sub_bawah": str(data.get("sub_bawah") or "").strip()[:40],
        "posisi_inset": "kanan" if str(data.get("posisi_inset", "")).lower().startswith("kanan") else "kiri",
        "warna": warna.upper(),
    }


def rancang_thumbnail_pro(judul, frames, cfg):
    _, niche_seo, ekstra = konteks_niche(cfg)
    isi = []
    for i, p in enumerate(frames):
        im = PIL.Image.open(p).convert("RGB")
        im.thumbnail((640, 640))
        isi += [f"Gambar #{i}:", im]
    prompt = f"""Kamu adalah desainer thumbnail YouTube profesional untuk niche: {niche_seo}.
Judul video: "{judul}"
{ekstra}
Info subjek dari pengguna: {cfg['info'] or '-'}
Di atas ada {len(frames)} gambar kandidat (nomor 0 sampai {len(frames) - 1}) dari video.

Rancang thumbnail gaya "transformasi/review" yang ramai tapi rapi:
- gambar_utama: gambar paling tajam & menarik, subjek utama besar dan jelas (jadi latar penuh).
- gambar_before: gambar untuk kartu kecil miring. Bila video menunjukkan kondisi SEBELUM (kemasan, versi
  awal, sebelum dimodifikasi/dipasang/dimasak), pilih itu. Bila tidak ada, pilih sudut/detail lain yang
  menarik. Isi -1 bila tidak ada gambar yang cocok. Harus berbeda dari gambar_utama.
- label_inset: label kartu kecil, 1-2 kata, mis. "BEFORE", "SEBELUM", "DETAIL", "IN BOX". Kosongkan bila tidak perlu.
- headline: 2-4 kata, besar dan bikin penasaran, bahasa sama dengan judul. Untuk transformasi boleh pakai
  tanda panah, mis. "STOCK → CUSTOM" atau "NEW WHEELS!". Jangan menyalin judul utuh.
- sorot: kata dari headline yang diberi warna aksen.
- judul_bawah: nama subjek (mis. merek/model) HANYA bila jelas dari judul atau info pengguna; bila tidak, "".
- sub_bawah: keterangan singkat kategori, mis. "DIECAST CAR TRANSFORMATION" / "FOOD REVIEW", atau "".
- filmstrip: 0-3 nomor gambar lain (berbeda-beda, bukan gambar_utama) yang menunjukkan momen menarik.
- posisi_inset: "kiri" atau "kanan", sisi yang tidak menutupi subjek utama di gambar_utama.
- warna: warna aksen hex yang kontras dan cocok (mis. #FFB800, #FF6A00, #FFE600, #00E5FF).
Jangan mengarang merek, angka, harga, atau klaim yang tidak ada di judul/info.
Keluarkan HANYA JSON:
{{"gambar_utama": 0, "gambar_before": -1, "label_inset": "", "headline": "", "sorot": "", "judul_bawah": "",
  "sub_bawah": "", "filmstrip": [], "posisi_inset": "kiri", "warna": "#FFB800"}}"""
    model = genai.GenerativeModel(MODEL, generation_config={"response_mime_type": "application/json"})
    data = json.loads(model.generate_content(isi + [prompt]).text)
    if isinstance(data, list) and data:
        data = data[0]
    return rapikan_desain_pro(data, len(frames), judul)


def _miringkan(layer, k=MIRING):
    """Huruf miring (italic) untuk lapisan RGBA."""
    w, h = layer.size
    tambah = int(k * h)
    return layer.transform((w + tambah, h), PIL.Image.AFFINE, (1, k, -k * h, 0, 1, 0),
                           resample=PIL.Image.BICUBIC)


def _gradasi_v(size, atas, bawah):
    w, h = size
    g = PIL.Image.new("RGBA", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        g.putpixel((0, y), tuple(int(atas[i] + (bawah[i] - atas[i]) * t) for i in range(3)) + (255,))
    return g.resize((w, h))


def _lapisan_teks(baris, font, ukuran, aksen, sorot, stroke):
    """Gambar baris-baris kata ke lapisan RGBA transparan: garis hitam tebal, kata sorot bergradasi aksen."""
    tmp = ImageDraw.Draw(PIL.Image.new("L", (1, 1)))
    spasi = tmp.textlength(" ", font=font)
    tinggi_baris = int(ukuran * 1.12)
    lebar = int(max(tmp.textlength(" ".join(b), font=font) for b in baris)) + stroke * 2 + 20
    tinggi = tinggi_baris * len(baris) + stroke * 2 + int(ukuran * 0.3)
    layer = PIL.Image.new("RGBA", (lebar, tinggi), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    r = hex_rgb(aksen)
    terang = tuple(min(255, int(c + (255 - c) * 0.55)) for c in r)
    grad = _gradasi_v((lebar, tinggi), terang, r)
    y = stroke + 4
    for b in baris:
        lb = d.textlength(" ".join(b), font=font)
        x = (lebar - lb) / 2
        for kata in b:
            d.text((x, y), kata, font=font, fill=(0, 0, 0, 255), stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
            mask = PIL.Image.new("L", layer.size, 0)
            ImageDraw.Draw(mask).text((x, y), kata, font=font, fill=255)
            bersih = re.sub(r"\W", "", kata)
            if bersih and bersih in sorot:
                layer.paste(grad, (0, 0), mask)
            else:
                layer.paste((255, 255, 255, 255), (0, 0), mask)
            x += d.textlength(kata, font=font) + spasi
        y += tinggi_baris
    return layer


def _tempel_bayangan(base, layer, xy, geser=(8, 10), blur=10, kuat=0.65):
    x, y = int(xy[0]), int(xy[1])
    alpha = layer.split()[-1].point(lambda a: int(a * kuat))
    bayang = PIL.Image.new("RGBA", layer.size, (0, 0, 0, 0))
    bayang.putalpha(alpha)
    bayang = bayang.filter(ImageFilter.GaussianBlur(blur))
    base.alpha_composite(bayang, (max(0, x + geser[0]), max(0, y + geser[1])))
    base.alpha_composite(layer, (max(0, x), max(0, y)))


def _kartu(img, w, h, border=8, label="", aksen="#FFB800", sudut=-6):
    foto = ImageOps.fit(img.convert("RGB"), (w, h), method=PIL.Image.LANCZOS)
    kartu = PIL.Image.new("RGBA", (w + border * 2, h + border * 2), (255, 255, 255, 255))
    kartu.paste(foto, (border, border))
    if label:
        f = font_tebal(max(18, h // 8))
        d = ImageDraw.Draw(kartu)
        tl = d.textlength(label.upper(), font=f)
        tinggi = int(f.size * 1.35) if hasattr(f, "size") else 30
        d.rectangle([border, border, border + tl + 24, border + tinggi], fill=hex_rgb(aksen))
        d.text((border + 12, border + int(tinggi * 0.12)), label.upper(), font=f, fill=(0, 0, 0))
    return kartu.rotate(sudut, expand=True, resample=PIL.Image.BICUBIC)


def _panah_lengkung(base, p0, p1, p2, warna=(255, 255, 255), tebal=15):
    titik = []
    for i in range(41):
        t = i / 40
        titik.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t ** 2 * p2[0],
                      (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t ** 2 * p2[1]))
    ujung, sebelum = titik[-1], titik[-5]
    dx, dy = ujung[0] - sebelum[0], ujung[1] - sebelum[1]
    pj = max(1e-6, (dx * dx + dy * dy) ** 0.5)
    ux, uy = dx / pj, dy / pj
    kepala = tebal * 3.2

    def segitiga(skala):
        s = kepala * skala
        return [(ujung[0] + ux * s * 0.35, ujung[1] + uy * s * 0.35),
                (ujung[0] - ux * s + uy * s * 0.7, ujung[1] - uy * s - ux * s * 0.7),
                (ujung[0] - ux * s - uy * s * 0.7, ujung[1] - uy * s + ux * s * 0.7)]

    lapis = PIL.Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(lapis)
    garis = titik[:-3]
    d.line(garis, fill=(0, 0, 0, 255), width=tebal + 10, joint="curve")
    d.polygon(segitiga(1.25), fill=(0, 0, 0, 255))
    d.line(garis, fill=warna + (255,), width=tebal, joint="curve")
    d.polygon(segitiga(1.0), fill=warna + (255,))
    _tempel_bayangan(base, lapis, (0, 0), geser=(5, 6), blur=6, kuat=0.5)


def _vignette(img, kuat=0.55):
    W, H = img.size
    kecil = PIL.Image.new("L", (128, 72))
    for y in range(72):
        for x in range(128):
            dx, dy = (x - 63.5) / 63.5, (y - 35.5) / 35.5
            kecil.putpixel((x, y), int(255 * kuat * min(1.0, max(0.0, (dx * dx + dy * dy) ** 0.5 - 0.45) / 0.9)))
    mask = kecil.resize((W, H), PIL.Image.BICUBIC)
    return PIL.Image.composite(PIL.Image.new("RGB", (W, H), (0, 0, 0)), img, mask)


def _logo_bulat(path, d=110):
    logo = PIL.Image.open(path).convert("RGBA")
    logo = ImageOps.fit(logo, (d, d), method=PIL.Image.LANCZOS)
    mask = PIL.Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, d - 1, d - 1], fill=255)
    hasil = PIL.Image.new("RGBA", (d + 10, d + 10), (0, 0, 0, 0))
    ImageDraw.Draw(hasil).ellipse([0, 0, d + 9, d + 9], fill=(255, 255, 255, 255))
    isi = PIL.Image.new("RGBA", (d, d), (0, 0, 0, 0))
    isi.paste(logo, (0, 0), mask)
    hasil.alpha_composite(isi, (5, 5))
    return hasil


def _paskan_teks(baris_kata_fn, maks_w, maks_h, u_maks, u_min, maks_baris):
    """Cari ukuran font terbesar yang muat; baris_kata_fn(font) → daftar baris."""
    tmp = ImageDraw.Draw(PIL.Image.new("L", (1, 1)))
    for u in range(u_maks, u_min - 1, -4):
        f = font_tebal(u)
        b = baris_kata_fn(f)
        lebar = max(tmp.textlength(" ".join(x), font=f) for x in b) + u * MIRING * 1.2
        if len(b) <= maks_baris and lebar <= maks_w and len(b) * u * 1.12 <= maks_h:
            return f, u, b
    f = font_tebal(u_min)
    return f, u_min, baris_kata_fn(f)


def render_thumbnail_pro(frames, desain, logo_path=None):
    W, H = THUMB_W, THUMB_H
    aksen = desain["warna"]
    inset_kiri = desain["posisi_inset"] == "kiri"
    utama = PIL.Image.open(frames[desain["gambar_utama"]]).convert("RGB")

    # 1) latar: gambar utama penuh, warna dipertegas, vignette, gelap di atas & bawah untuk teks
    w, h = utama.size
    if w / h >= 1.2:
        latar = ImageOps.fit(utama, (W, H), method=PIL.Image.LANCZOS)
    else:
        latar = ImageOps.fit(utama, (W, H), method=PIL.Image.LANCZOS).filter(ImageFilter.GaussianBlur(26))
        latar = ImageEnhance.Brightness(latar).enhance(0.55)
        fg = utama.copy()
        fg.thumbnail((int(W * 0.46), H), PIL.Image.LANCZOS)
        latar.paste(fg, ((W - fg.size[0]) // 2 + (90 if inset_kiri else -90), H - fg.size[1]))
    latar = ImageEnhance.Color(latar).enhance(1.3)
    latar = ImageEnhance.Contrast(latar).enhance(1.12)
    latar = ImageEnhance.Sharpness(latar).enhance(1.5)
    latar = _vignette(latar)
    gelap = PIL.Image.new("L", (1, H))
    for y in range(H):
        atas = max(0.0, 1 - y / (H * 0.38)) * 150
        bawah = max(0.0, (y - H * 0.62) / (H * 0.38)) * 170
        gelap.putpixel((0, y), int(max(atas, bawah)))
    latar = PIL.Image.composite(PIL.Image.new("RGB", (W, H), (0, 0, 0)), latar, gelap.resize((W, H)))
    kanvas = latar.convert("RGBA")

    sorot = {re.sub(r"\W", "", s) for s in desain.get("sorot", "").upper().split()}

    # 2) kartu inset (BEFORE) miring + panah melengkung menuju subjek
    if desain["gambar_before"] >= 0:
        img_b = PIL.Image.open(frames[desain["gambar_before"]])
        kartu = _kartu(img_b, 330, 220, label=desain["label_inset"], aksen=aksen, sudut=6 if inset_kiri else -6)
        kx = 40 if inset_kiri else W - kartu.size[0] - 40
        ky = 205
        _tempel_bayangan(kanvas, kartu, (kx, ky))
        kw_, kh_ = kartu.size
        if inset_kiri:
            p0 = (kx + kw_ - 6, ky + kh_ * 0.62)
            p2 = (W * 0.52, H * 0.6)
        else:
            p0 = (kx + 6, ky + kh_ * 0.62)
            p2 = (W * 0.48, H * 0.6)
        p1 = ((p0[0] + p2[0]) / 2, min(p0[1], p2[1]) - 110)  # melengkung ke atas
        _panah_lengkung(kanvas, p0, p1, p2)

    # 3) headline besar miring di atas
    kata = desain["headline"].upper().replace("->", "→").split()
    batas_w = W - 2 * (170 if logo_path else 60)
    f, u, baris = _paskan_teks(lambda fnt: _bungkus(ImageDraw.Draw(kanvas), kata, fnt, batas_w * 0.92),
                               batas_w, H * 0.3, 150, 56, 2)
    lap = _lapisan_teks(baris, f, u, aksen, sorot, max(6, u // 11))
    lap = _miringkan(lap).rotate(4, expand=True, resample=PIL.Image.BICUBIC)
    if lap.size[0] > batas_w:
        lap = lap.resize((int(batas_w), int(lap.size[1] * batas_w / lap.size[0])), PIL.Image.LANCZOS)
    _tempel_bayangan(kanvas, lap, ((W - lap.size[0]) / 2, 10), geser=(6, 8), blur=8)

    # 4) blok nama subjek di kiri bawah + pita keterangan
    lebar_blok = W * 0.5
    y_bawah = H - 28
    if desain["sub_bawah"]:
        fs = font_tebal(30)
        d = ImageDraw.Draw(kanvas)
        teks_sub = desain["sub_bawah"].upper()
        tl = d.textlength(teks_sub, font=fs)
        pita = PIL.Image.new("RGBA", (int(tl + 36), 46), hex_rgb(aksen) + (255,))
        ImageDraw.Draw(pita).text((18, 6), teks_sub, font=fs, fill=(0, 0, 0))
        pita = _miringkan(pita, 0.25)
        y_bawah -= pita.size[1]
        _tempel_bayangan(kanvas, pita, (40, y_bawah), geser=(4, 5), blur=5)
        y_bawah -= 6
    if desain["judul_bawah"]:
        kata_b = desain["judul_bawah"].upper().split()
        fb, ub, bb = _paskan_teks(lambda fnt: _bungkus(ImageDraw.Draw(kanvas), kata_b, fnt, lebar_blok * 0.9),
                                  lebar_blok, H * 0.28, 96, 40, 2)
        lb = _miringkan(_lapisan_teks(bb, fb, ub, aksen, set(), max(5, ub // 12)))
        _tempel_bayangan(kanvas, lb, (24, y_bawah - lb.size[1] + 10), geser=(5, 6), blur=6)

    # 5) filmstrip kecil di kanan bawah
    film = desain.get("filmstrip") or []
    if film:
        kw, kh, jarak = 170, 104, 14
        x = W - 40 - len(film) * (kw + 8) - (len(film) - 1) * jarak
        for n in film:
            k = _kartu(PIL.Image.open(frames[n]), kw, kh, border=4, sudut=0)
            _tempel_bayangan(kanvas, k, (x, H - kh - 8 - 34), geser=(4, 5), blur=5)
            x += kw + 8 + jarak

    # 6) logo channel di kanan atas
    if logo_path and os.path.exists(logo_path):
        lg = _logo_bulat(logo_path)
        _tempel_bayangan(kanvas, lg, (W - lg.size[0] - 28, 24), geser=(3, 4), blur=5)

    out = os.path.join(folder_kerja(), f"thumbnail_{uuid.uuid4().hex[:6]}.jpg")
    kanvas.convert("RGB").save(out, quality=92)
    return out


def buat_thumbnail(judul, cfg, desain=None, gaya=GAYA_PRO, logo_path=None):
    """desain=None → AI merancang sesuai gaya; desain diisi → render ulang tanpa memanggil AI."""
    frames = ambil_frame_kandidat()
    pro = (desain or {}).get("gaya") == "pro" if desain else gaya == GAYA_PRO
    if pro:
        desain = rancang_thumbnail_pro(judul, frames, cfg) if desain is None else \
            rapikan_desain_pro(desain, len(frames), judul)
        return {"path": render_thumbnail_pro(frames, desain, logo_path), "desain": desain}
    if desain is None:
        desain = rancang_thumbnail(judul, frames, cfg)
    else:
        desain = rapikan_desain(desain, len(frames), judul)
    img = PIL.Image.open(frames[desain["gambar"]])
    return {"path": render_thumbnail(img, desain), "desain": desain}


def simpan_thumbnail(judul, hasil):
    thumbs = st.session_state.setdefault("thumbs", {})
    lama = (thumbs.get(judul) or {}).get("path")
    if lama and lama != hasil["path"] and os.path.exists(lama):
        os.remove(lama)
    thumbs[judul] = hasil


# --- TERJEMAHAN KE BAHASA INDONESIA (untuk memahami narasi non-Indonesia) ---
def perlu_terjemahan(bahasa):
    return bahasa != "Bahasa Indonesia"


def terjemahkan(teks, bahasa_asal):
    prompt = f"""Terjemahkan teks {bahasa_asal} berikut ke Bahasa Indonesia yang natural dan mudah dipahami.
Pertahankan nama produk/tempat dan istilah khas niche/komunitas apa adanya, boleh beri penjelasan singkat
dalam kurung bila istilahnya sulit.
Bila ada baris berformat "angka | teks", pertahankan angka dan tanda | persis sama, terjemahkan teksnya saja.
Baris judul dalam kurung siku seperti [Scene 1 – Opening] biarkan apa adanya.
Keluarkan HANYA hasil terjemahan.

Teks:
{teks}"""
    return genai.GenerativeModel(MODEL).generate_content(prompt).text.strip()


# --- NASKAH <-> EDITOR ---
def segmen_ke_teks(scene, segmen):
    if scene["mode"] == "segmen":
        return "\n".join(f"{s['mulai']:.1f} | {s['teks']}" for s in segmen)
    return " ".join(s["teks"] for s in segmen)


def teks_ke_segmen(scene, teks):
    if scene["mode"] != "segmen":
        teks = teks.strip()
        return [{"mulai": 0.0, "teks": teks}] if teks else []
    hasil = []
    for baris in teks.splitlines():
        if "|" not in baris:
            continue
        a, b = baris.split("|", 1)
        try:
            hasil.append({"mulai": float(a.strip().replace(",", ".")), "teks": b.strip()})
        except ValueError:
            continue
    return sorted([h for h in hasil if h["teks"]], key=lambda s: s["mulai"])


# --- VOICE-OVER ---
async def _tts(text, voice, rate, out):
    await edge_tts.Communicate(text, voice, rate=rate).save(out)


def tts(text, voice, out, rate_pct=0):
    asyncio.run(_tts(text, voice, f"{rate_pct:+d}%", out))
    a = AudioFileClip(out)
    d = a.duration
    a.close()
    return d


def tts_pas_durasi(text, voice, out, jatah):
    """Buat suara; bila lebih panjang dari jatah waktu, percepat (maks +50%)."""
    d = tts(text, voice, out)
    if d > jatah:
        rate = min(50, int((d / jatah - 1) * 100) + 5)
        d = tts(text, voice, out, rate)
    return d


def buat_audio_scene(sid, segmen, durasi, voice):
    folder = folder_kerja()
    parts, t_akhir = [], 0.0
    for i, seg in enumerate(segmen):
        mulai = max(min(seg["mulai"], durasi), t_akhir)
        if mulai > durasi - 0.5:
            break
        berikut = segmen[i + 1]["mulai"] if i + 1 < len(segmen) else durasi
        jatah = min(max(berikut - mulai, 1.5), durasi - mulai)
        out = os.path.join(folder, f"{sid}_vo_{i}_{uuid.uuid4().hex[:6]}.mp3")
        d = tts_pas_durasi(seg["teks"], voice, out, jatah)
        parts.append((out, mulai))
        t_akhir = mulai + d + 0.2
    return parts


def buat_audio_auto(segmen_per_scene, batas, durasi, voice):
    """Voice-over seluruh video: tiap scene dibuat di dalam rentangnya, lalu digeser ke detik absolut."""
    parts = []
    for s, (a, b) in zip(SCENES, batas_ke_rentang(batas, durasi)):
        rel = [{"mulai": (x["mulai"] - a) if s["mode"] == "segmen" else 0.0, "teks": x["teks"]}
               for x in segmen_per_scene.get(s["id"], [])]
        for path, mulai in buat_audio_scene(f"auto_{s['id']}", rel, b - a, voice):
            parts.append((path, a + mulai))
    return parts


# --- RAKIT & RENDER ---
def rakit_scene(data, vol_asli):
    """Kembalikan (clip dengan audio baru, daftar objek yang harus ditutup)."""
    video = load_clip(data["video"])
    tutup = [video]
    lapisan = []
    if vol_asli > 0 and video.audio is not None:
        lapisan.append(video.audio.volumex(vol_asli))
    for path, mulai in data.get("audio", []):
        a = AudioFileClip(path)
        tutup.append(a)
        if mulai < video.duration:
            lapisan.append(a.set_start(mulai))
    if lapisan:
        hasil = video.set_audio(CompositeAudioClip(lapisan).set_duration(video.duration))
    else:
        hasil = video.without_audio()
    return hasil, tutup


def tulis_video(clip, out, fps):
    clip.write_videofile(
        out, codec="libx264", audio_codec="aac", fps=fps, preset="ultrafast", threads=4, logger=None,
        temp_audiofile=os.path.join(folder_kerja(), f"tmp_{uuid.uuid4().hex[:8]}.m4a"),
    )


def tutup_semua(objs):
    for o in objs:
        try:
            o.close()
        except Exception:
            pass


def render_preview_scene(sid, vol_asli):
    data = data_scene(sid)
    clip, tutup = rakit_scene(data, vol_asli)
    out = os.path.join(folder_kerja(), f"{sid}_preview_{uuid.uuid4().hex[:6]}.mp4")
    try:
        tulis_video(clip, out, clip.fps)
    finally:
        tutup_semua(tutup)
    lama = data.get("preview")
    if lama and os.path.exists(lama):
        os.remove(lama)
    data["preview"] = out


def proses_suara_dan_preview(sid, segmen, cfg):
    data = data_scene(sid)
    data["segmen"] = segmen
    data["audio"] = buat_audio_scene(sid, segmen, data["info"]["durasi"], cfg["voice"])
    render_preview_scene(sid, cfg["vol_asli"])
    data["selesai"] = True


# --- VIDEO FULL (gabungan semua scene) ---
TRANSISI = ["Crossfade (memudar silang)", "Fade ke hitam", "Tanpa transisi (potong langsung)"]
UKURAN_FULL = {
    "Ikuti ukuran scene pertama": None,
    "Portrait 1080x1920 (Shorts/Reels/TikTok)": (1080, 1920),
    "Landscape 1920x1080 (YouTube)": (1920, 1080),
}
MODE_ISI = ["Bar hitam (gambar utuh)", "Potong agar penuh (crop)"]


def genap(x):
    return max(2, int(round(x / 2)) * 2)


def sesuaikan_ukuran(clip, W, H, mode_isi):
    """Samakan ukuran klip ke W×H: bar hitam (letterbox) atau crop tengah."""
    w, h = clip.size
    if (w, h) == (W, H):
        return clip
    if mode_isi == MODE_ISI[1]:
        skala = max(W / w, H / h)
        besar = clip.resize((genap(w * skala), genap(h * skala)))
        bw, bh = besar.size
        return besar.crop(x_center=bw / 2, y_center=bh / 2, width=W, height=H)
    skala = min(W / w, H / h)
    kecil = clip.resize((genap(w * skala), genap(h * skala)))
    return CompositeVideoClip([kecil.set_position("center")], size=(W, H), bg_color=(0, 0, 0))


def format_waktu(detik):
    detik = int(round(detik))
    j, sisa = divmod(detik, 3600)
    m, s = divmod(sisa, 60)
    return f"{j}:{m:02d}:{s:02d}" if j else f"{m}:{s:02d}"


def hitung_chapters(daftar, transisi, d_tr):
    """daftar = [(judul_scene, durasi)] → [(detik_mulai, judul)] sesuai transisi yang dipakai."""
    hasil, t = [], 0.0
    for i, (judul, dur) in enumerate(daftar):
        hasil.append((t, judul))
        t += dur - (d_tr if transisi == TRANSISI[0] and i < len(daftar) - 1 else 0)
    return hasil


def tanda_video_full(sids, opsi):
    """Sidik isi + pengaturan; berubah bila ada scene yang dirender ulang atau opsi diganti."""
    return json.dumps({"scene": [(s, data_scene(s).get("preview")) for s in sids], "opsi": opsi}, sort_keys=True)


def lapisi_musik(lapisan, musik_path, total, vol_musik, tutup):
    m = AudioFileClip(musik_path)
    tutup.append(m)
    m = afx.audio_loop(m, duration=total) if m.duration < total else m.subclip(0, total)
    m = m.volumex(vol_musik).audio_fadein(1.0).audio_fadeout(min(3.0, total / 4))
    lapisan.append(m)


def render_video_full(sids, opsi, musik_path=None):
    tutup, clips = [], []
    try:
        for s in sids:
            c = VideoFileClip(data_scene(s)["preview"])
            tutup.append(c)
            clips.append(c)

        ukuran = UKURAN_FULL[opsi["ukuran"]] or clips[0].size
        W, H = genap(ukuran[0]), genap(ukuran[1])
        fps = min(60, clips[0].fps or 30)
        clips = [sesuaikan_ukuran(c, W, H, opsi["mode_isi"]) for c in clips]

        # durasi transisi tidak boleh lebih dari separuh klip terpendek
        d = min(opsi["durasi_transisi"], min(c.duration for c in clips) / 2) if len(clips) > 1 else 0
        transisi = opsi["transisi"]
        if transisi == TRANSISI[0] and d > 0:
            jadi = []
            for i, c in enumerate(clips):
                if i > 0:
                    c = c.crossfadein(d).audio_fadein(d)
                if i < len(clips) - 1:
                    c = c.audio_fadeout(d)
                jadi.append(c)
            final = concatenate_videoclips(jadi, method="compose", padding=-d)
        elif transisi == TRANSISI[1] and d > 0:
            jadi = [c.fadein(d / 2).fadeout(d / 2).audio_fadein(d / 2).audio_fadeout(d / 2) for c in clips]
            final = concatenate_videoclips(jadi, method="chain")
        else:
            d = 0
            final = concatenate_videoclips(clips, method="chain")

        if opsi["fade_awal_akhir"]:
            final = final.fadein(0.5).fadeout(0.8).audio_fadeout(0.8)

        total = final.duration
        if musik_path:
            lapisan = [final.audio] if final.audio is not None else []
            lapisi_musik(lapisan, musik_path, total, opsi["vol_musik"], tutup)
            final = final.set_audio(CompositeAudioClip(lapisan).set_duration(total))

        out = os.path.join(folder_kerja(), f"video_full_{uuid.uuid4().hex[:6]}.mp4")
        tulis_video(final, out, fps)
        tutup.append(final)
    finally:
        tutup_semua(tutup)

    daftar = [(SCENE_BY_ID[s]["judul"].split("–", 1)[-1].strip(), data_scene(s)["info"]["durasi"]) for s in sids]
    return {"path": out, "durasi": total, "ukuran": (W, H),
            "chapters": hitung_chapters(daftar, transisi if d > 0 else TRANSISI[2], d)}


# --- RENDER MODE OTOMATIS (1 video utuh + semua voice-over) ---
def render_auto_full(A, opsi, musik_path, vol_asli):
    tutup = []
    try:
        video = load_clip(A["video"])
        tutup.append(video)
        total = video.duration
        lapisan = []
        if vol_asli > 0 and video.audio is not None:
            lapisan.append(video.audio.volumex(vol_asli))
        for path, mulai in A.get("audio", []):
            a = AudioFileClip(path)
            tutup.append(a)
            if mulai < total:
                lapisan.append(a.set_start(mulai))
        if musik_path:
            lapisi_musik(lapisan, musik_path, total, opsi["vol_musik"], tutup)
        clip = video.set_audio(CompositeAudioClip(lapisan).set_duration(total)) if lapisan else video.without_audio()

        ukuran = UKURAN_FULL[opsi["ukuran"]] or clip.size
        W, H = genap(ukuran[0]), genap(ukuran[1])
        clip = sesuaikan_ukuran(clip, W, H, opsi["mode_isi"])
        if opsi["fade_awal_akhir"]:
            clip = clip.fadein(0.5).fadeout(0.8).audio_fadeout(0.8)

        out = os.path.join(folder_kerja(), f"video_full_auto_{uuid.uuid4().hex[:6]}.mp4")
        tulis_video(clip, out, min(60, video.fps or 30))
    finally:
        tutup_semua(tutup)

    chapters = [(a, s["judul"].split("–", 1)[-1].strip())
                for s, (a, _) in zip(SCENES, batas_ke_rentang(A["batas"], total))]
    return {"path": out, "durasi": total, "ukuran": (W, H), "chapters": chapters}


def tanda_auto(A, opsi, cfg):
    return json.dumps({"batas": A.get("batas"), "naskah": A.get("naskah"), "opsi": opsi,
                       "voice": cfg["voice"], "vol": cfg["vol_asli"]}, sort_keys=True)


def suara_dan_render_auto(A, cfg, opsi, musik_path):
    """Buat voice-over dari naskah + batas saat ini, lalu render video full."""
    durasi = A["info"]["durasi"]
    segs = {s["id"]: teks_ke_segmen(s, A["naskah"].get(s["id"], "")) for s in SCENES}
    if not any(segs.values()):
        raise RuntimeError("Naskah kosong atau formatnya tidak terbaca.")
    for p, _ in A.get("audio", []):
        if os.path.exists(p):
            os.remove(p)
    A["audio"] = buat_audio_auto(segs, A["batas"], durasi, cfg["voice"])
    hasil = render_auto_full(A, opsi, musik_path, cfg["vol_asli"])
    lama = (A.get("full") or {}).get("path")
    if lama and lama != hasil["path"] and os.path.exists(lama):
        os.remove(lama)
    hasil["tanda"] = tanda_auto(A, opsi, cfg)
    A["full"] = hasil


def simpan_musik(musik_up, nama, kunci_tanda):
    if musik_up is None:
        return None, None
    tanda = f"{musik_up.name}-{musik_up.size}"
    ext = os.path.splitext(musik_up.name)[1] or ".mp3"
    path = os.path.join(folder_kerja(), f"{nama}{ext}")
    if st.session_state.get(kunci_tanda) != tanda or not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(musik_up.getbuffer())
        st.session_state[kunci_tanda] = tanda
    return path, tanda


# =================== UI ===================
st.title("🎬 Zar's Video Automator Pro")
st.markdown("Automasi video untuk niche apa pun. **Otomatis 1 Video**: upload satu video utuh → AI membagi jadi "
            "Scene 1–5, menulis cerita, voice-over, dan langsung jadi **video full**. **Per Scene**: upload & "
            "kerjakan tiap scene satu per satu lalu gabungkan.")
st.radio("🧭 Mode kerja:", [MODE_AUTO, MODE_PER_SCENE], horizontal=True, key="mode_app")

# --- PENGATURAN GLOBAL (berlaku untuk semua scene) ---
st.subheader("1. Pengaturan Konten")
niche = st.selectbox("🎯 Niche / Jenis Konten:", list(PRESETS),
                     help="Otomatis = AI menebak jenis konten dari video. Pilih niche tertentu agar isi tiap "
                          "scene lebih tajam, atau Bebas untuk menulis peran sendiri.")
peran_bebas = ""
if niche == NICHE_BEBAS:
    peran_bebas = st.text_input("Peran narator / niche kamu:",
                                placeholder="Contoh: reviewer skincare untuk remaja Indonesia, "
                                            "atau pelatih kucing yang lucu dan informatif")
elif niche == NICHE_OTOMATIS:
    t = st.session_state.get("topik")
    if t:
        st.success(f"🤖 Terdeteksi: **{t.get('niche') or '-'}** · {t.get('topik') or '-'} "
                   f"(narator: {t.get('persona') or '-'})")
        if st.button("🔄 Deteksi ulang di proses berikutnya"):
            st.session_state.topik = None
            st.rerun()
    else:
        st.caption("Topik akan dideteksi otomatis dari video pertama yang diproses, lalu dipakai untuk semua scene.")

c1, c2, c3 = st.columns(3)
with c1:
    bahasa = st.selectbox("Pilih Bahasa Narasi:", list(VOICE_MAP))
    pilihan_suara = VOICE_MAP[bahasa]
    voice_opt = st.selectbox("Pilih Karakter Suara:", list(pilihan_suara), key=f"suara_{bahasa}",
                             help="Daftar suara otomatis mengikuti bahasa narasi.")
    gaya = st.selectbox("Gaya Bicara:", ["Energetik/Semangat", "Ceria/Friendly", "Dramatis", "Deep/Filosofis",
                                          "Formal/Profesional", "Santai/Conversational", "Otoriter/Tegas",
                                          "Persuasif (Sales)", "Misterius/Suspense", "Sarkas/Lucu"])
with c2:
    kategori = st.selectbox("Nuansa Video:", ["Review Produk (Detail)", "Soft Sell (Showcase)",
                                              "Hard Sell (Persuasif)", "Cinematic Showcase",
                                              "Storytelling/Bercerita", "Edukasi/Informatif",
                                              "Stand Up Comedy/Parodi", "Daily Vlog/Hunting"],
                            help="Menentukan nuansa cerita. Isi tiap bagian ditentukan oleh scene.")
with c3:
    vol_asli = st.slider("Volume suara asli video", 0.0, 1.0, 0.0, 0.05,
                         help="0 = suara asli dibisukan, hanya voice-over.")
info_subjek = st.text_input("📌 Info Subjek Video (Opsional, sangat disarankan):",
                            placeholder=PRESETS[niche]["contoh"])
instruksi_user = st.text_area("✍️ Instruksi Tambahan (Opsional):",
                              placeholder="Contoh: Sebutkan 'Gaskeun', mention nama channel...")

with st.expander("⚙️ Sesuaikan isi tiap scene (opsional)"):
    st.caption("Ubah tugas tiap scene sesuai kebutuhan videomu. Perubahan disimpan per niche.")
    for s in bangun_scenes(niche, pakai_editan=False):
        st.text_area(s["judul"], value=s["tugas"], key=kunci_tugas(niche, s["id"]), height=90)
    if st.button("↩️ Kembalikan ke bawaan niche ini"):
        for sid_ in SCENE_IDS:
            st.session_state.pop(kunci_tugas(niche, sid_), None)
        st.rerun()

SCENES = bangun_scenes(niche)
SCENE_BY_ID = {s["id"]: s for s in SCENES}

cfg = {"voice": pilihan_suara[voice_opt], "gaya": gaya, "bahasa": bahasa, "kategori": kategori,
       "instruksi": instruksi_user, "vol_asli": vol_asli, "info": info_subjek,
       "niche": niche, "peran_bebas": peran_bebas}


# =================== MODE OTOMATIS 1 VIDEO ===================
def ui_auto(A, info):
    kiri, kanan = st.columns(2)
    with kiri:
        st.markdown("**Video asli**")
        st.video(A["video"])
    with kanan:
        pembagian = st.radio("Pembagian scene:", PEMBAGIAN, key="af_bagi",
                             help="AI = potongan scene disesuaikan isi video (mis. momen aksi masuk Scene 4). "
                                  "Bagi rata = 5 bagian sama panjang.")
        ukuran_opt = st.selectbox("Ukuran video:", list(UKURAN_FULL), key="af_ukuran")
        mode_isi = st.selectbox("Bila ukuran berbeda:", MODE_ISI, key="af_isi")
        fade_ujung = st.checkbox("Fade in di awal & fade out di akhir", value=True, key="af_fade")
        musik_up = st.file_uploader("🎵 Musik latar (opsional)", type=["mp3", "wav", "m4a", "aac", "ogg"],
                                    key="af_musik", help="Diulang otomatis bila lebih pendek. Pakai musik bebas royalti.")
        vol_musik = st.slider("Volume musik latar", 0.0, 1.0, 0.12, 0.01, key="af_volmusik",
                              disabled=musik_up is None)
    musik_path, tanda_musik = simpan_musik(musik_up, "musik_auto", "af_musik_tanda")
    opsi = {"ukuran": ukuran_opt, "mode_isi": mode_isi, "fade_awal_akhir": fade_ujung,
            "vol_musik": vol_musik if musik_path else 0, "musik": tanda_musik}

    if st.button("⚡ Proses Otomatis: Bagi Scene → Cerita → Voice-over → Video Full", type="primary",
                 use_container_width=True):
        try:
            with st.status("Memproses video otomatis...", expanded=True) as status:
                st.write("🔍 AI menganalisis video, membagi Scene 1–5 & menulis cerita...")
                batas, segs = analisis_auto(A["video"], info["durasi"], cfg, pembagian == PEMBAGIAN[0])
                if not any(segs.values()):
                    raise RuntimeError("AI tidak menghasilkan narasi. Coba ulangi.")
                A["batas"] = batas
                A["naskah"] = {s["id"]: segmen_ke_teks(s, segs.get(s["id"], [])) for s in SCENES}
                A["bahasa"] = cfg["bahasa"]
                A["ver"] = A.get("ver", 0) + 1
                A.pop("terjemahan", None)
                st.write("✂️ Pembagian: " + " · ".join(
                    f"S{i} {format_waktu(a)}–{format_waktu(b)}"
                    for i, (a, b) in enumerate(batas_ke_rentang(batas, info["durasi"]), 1)))
                if perlu_terjemahan(cfg["bahasa"]):
                    st.write("🌐 Menerjemahkan narasi ke Bahasa Indonesia...")
                    try:
                        A["terjemahan_dari"] = gabung_naskah_auto(A)
                        A["terjemahan"] = terjemahkan(A["terjemahan_dari"], cfg["bahasa"])
                    except Exception as e:
                        st.write(f"⚠️ Terjemahan gagal ({e}), bisa diulang dengan tombol Terjemahkan.")
                st.write("🔊 Membuat voice-over semua scene & merender video full...")
                suara_dan_render_auto(A, cfg, opsi, musik_path)
                status.update(label="✅ Video full otomatis selesai!", state="complete")
        except Exception as e:
            st.error(f"Gagal: {e}")

    if A.get("naskah"):
        with st.expander("✏️ Edit pembagian scene & naskah", expanded=not A.get("full")):
            ver = A.get("ver", 0)
            st.markdown("**Detik mulai tiap scene**")
            kolom = st.columns(len(SCENES))
            batas_baru = []
            for i, (k, s) in enumerate(zip(kolom, SCENES)):
                with k:
                    if i == 0:
                        st.number_input(s["judul"], value=0.0, disabled=True, key=f"af_b0_{ver}")
                        batas_baru.append(0.0)
                    else:
                        batas_baru.append(st.number_input(
                            s["judul"], min_value=0.0, max_value=float(info["durasi"]),
                            value=float(A["batas"][i]), step=0.5, key=f"af_b{i}_{ver}"))
            st.caption("Naskah Scene Action memakai format `detik | teks` dengan detik ABSOLUT di video utuh.")
            for s, (a, b) in zip(SCENES, batas_ke_rentang(A["batas"], info["durasi"])):
                teks = st.text_area(f"📝 {s['judul']} ({format_waktu(a)}–{format_waktu(b)})",
                                    value=A["naskah"].get(s["id"], ""), key=f"af_naskah_{s['id']}_{ver}",
                                    height=150 if s["mode"] == "segmen" else 110)
                A["naskah"][s["id"]] = teks
            if st.button("🔊 Buat ulang suara & render ulang video full", use_container_width=True):
                A["batas"] = normalisasi_batas(batas_baru, info["durasi"])
                if A["batas"] != [round(x, 1) for x in batas_baru]:
                    st.info("ℹ️ Detik mulai disesuaikan otomatis agar urut dan tiap scene cukup panjang.")
                A["ver"] = ver + 1
                with st.spinner("Membuat suara & merender video full..."):
                    try:
                        suara_dan_render_auto(A, cfg, opsi, musik_path)
                    except Exception as e:
                        st.error(f"Gagal: {e}")

        bahasa_naskah = A.get("bahasa", cfg["bahasa"])
        gabungan = gabung_naskah_auto(A)
        if gabungan and perlu_terjemahan(bahasa_naskah):
            with st.expander("🇮🇩 Terjemahan Bahasa Indonesia (hanya untuk dibaca)"):
                if A.get("terjemahan"):
                    st.write(A["terjemahan"])
                if A.get("terjemahan") and A.get("terjemahan_dari") != gabungan:
                    st.caption("⚠️ Naskah sudah diubah setelah diterjemahkan. Klik Terjemahkan untuk memperbarui.")
                if st.button("🌐 Terjemahkan naskah", key="af_tr", use_container_width=True):
                    with st.spinner("Menerjemahkan..."):
                        try:
                            A["terjemahan"] = terjemahkan(gabungan, bahasa_naskah)
                            A["terjemahan_dari"] = gabungan
                            st.rerun()
                        except Exception as e:
                            st.error(f"Gagal menerjemahkan: {e}")

    full = A.get("full")
    if full and os.path.exists(full.get("path", "")):
        if full.get("tanda") != tanda_auto(A, opsi, cfg):
            st.warning("⚠️ Naskah atau pengaturan berubah sejak video terakhir dirender. Klik "
                       "\"Buat ulang suara & render ulang\" agar hasilnya ikut diperbarui.")
        st.markdown("**🎞️ Hasil video full**")
        st.video(full["path"])
        st.caption(f"Durasi {format_waktu(full['durasi'])} · {full['ukuran'][0]}x{full['ukuran'][1]}")
        f1, f2 = st.columns(2)
        with f1:
            with open(full["path"], "rb") as f:
                st.download_button("📥 Download Video Full (.mp4)", data=f.read(), file_name="Video_Full.mp4",
                                   mime="video/mp4", key="af_dl", use_container_width=True)
        with f2:
            isi = gabung_naskah_auto(A)
            if A.get("terjemahan") and A.get("terjemahan_dari") == isi:
                isi += "\n\n--- TERJEMAHAN BAHASA INDONESIA ---\n" + A["terjemahan"]
            st.download_button("📄 Download Naskah Lengkap (.txt)", data=isi or "-",
                               file_name="Naskah_Video_Full.txt", mime="text/plain", key="af_dlt",
                               use_container_width=True)
        st.markdown("**Chapters YouTube** (otomatis dipakai di deskripsi bagian 3):")
        st.code(teks_chapters(), language=None)
        rentang = batas_ke_rentang(A["batas"], full["durasi"])
        if any(b - a < 10 for a, b in rentang):
            st.caption("ℹ️ YouTube hanya menampilkan chapters bila tiap bagian ≥10 detik (video minimal ±50 detik).")


if mode_auto():
    st.subheader("2. ⚡ Otomatis: 1 Video → Scene 1–5 → Video Full")
    st.caption("Upload SATU video utuh. AI membaginya jadi 5 scene sesuai niche, menulis cerita yang nyambung, "
               "membuat voice-over, lalu langsung merender video full beserta chapters.")
    A = auto_state()
    up_a = st.file_uploader("Video utuh", type=["mp4", "mov", "avi"], key="up_auto")
    if up_a is not None:
        tanda = f"{up_a.name}-{up_a.size}"
        if A.get("tanda") != tanda:
            ext = os.path.splitext(up_a.name)[1] or ".mp4"
            path = os.path.join(folder_kerja(), f"auto_src{ext}")
            with open(path, "wb") as f:
                f.write(up_a.getbuffer())
            A.clear()
            A.update({"tanda": tanda, "nama_file": up_a.name, "video": path, "info": info_video(path)})
    if not A.get("video"):
        st.info("Upload satu video utuh untuk diproses otomatis menjadi Scene 1–5.")
    else:
        info = A["info"]
        st.info(f"📹 **{A.get('nama_file', 'video')}** · {info['tipe']} | Resolusi: {info['lebar']}x{info['tinggi']} | "
                f"FPS: {info['fps']:.0f} | Durasi: {info['durasi']:.1f} detik")
        if info["durasi"] < DURASI_MIN_AUTO:
            st.error(f"Video terlalu pendek untuk dibagi 5 scene (minimal {DURASI_MIN_AUTO:.0f} detik).")
        else:
            ui_auto(A, info)

# =================== MODE PER SCENE ===================
if not mode_auto():
    # --- PILIH SCENE ---
    st.subheader("2. Proses per Scene")

    def label_scene(sid):
        d = data_scene(sid)
        ikon = "✅" if d.get("selesai") else ("📤" if d.get("video") else "⬜")
        return f"{ikon} {SCENE_BY_ID[sid]['judul']}"

    sid = st.radio("Pilih scene yang mau dikerjakan:", [s["id"] for s in SCENES],
                   format_func=label_scene, horizontal=True, key="scene_aktif")
    scene = SCENE_BY_ID[sid]
    nomor = [s["id"] for s in SCENES].index(sid) + 1
    data = data_scene(sid)

    st.markdown(f"### {scene['judul']}")
    st.caption(scene["tugas"])

    up = st.file_uploader(f"Video {scene['judul']}", type=["mp4", "mov", "avi"], key=f"up_{sid}")
    # file baru → simpan & reset hasil scene ini
    if up is not None:
        tanda = f"{up.name}-{up.size}"
        if data.get("tanda") != tanda:
            ext = os.path.splitext(up.name)[1] or ".mp4"
            path = os.path.join(folder_kerja(), f"{sid}_src{ext}")
            with open(path, "wb") as f:
                f.write(up.getbuffer())
            data.clear()
            data.update({"tanda": tanda, "nama_file": up.name, "video": path, "info": info_video(path)})

    def set_naskah(teks):
        """Naskah disimpan di data scene (bukan state widget) agar tidak hilang saat pindah scene."""
        data["naskah"] = teks
        data["ver"] = data.get("ver", 0) + 1  # key widget baru → isi text area ikut diperbarui

    if not data.get("video"):
        st.info("Upload video untuk scene ini.")
    else:
        info = data["info"]
        st.info(f"📹 **{data.get('nama_file', 'video')}** · {info['tipe']} | Resolusi: {info['lebar']}x{info['tinggi']} | "
                f"FPS: {info['fps']:.0f} | Durasi: {info['durasi']:.1f} detik")

        kiri, kanan = st.columns(2)
        with kiri:
            st.markdown("**Video asli**")
            st.video(data["video"])

        with kanan:
            if st.button("🤖 Analisis + Buat Cerita + Voice-over", key=f"proses_{sid}", use_container_width=True):
                try:
                    with st.status(f"Memproses {scene['judul']}...", expanded=True) as status:
                        st.write("🔍 AI menganalisis video & menulis cerita...")
                        segmen = buat_narasi(scene, data["video"], info["durasi"], cfg)
                        if not segmen:
                            raise RuntimeError("AI tidak menghasilkan narasi. Coba ulangi.")
                        set_naskah(segmen_ke_teks(scene, segmen))
                        data["bahasa"] = cfg["bahasa"]
                        data.pop("terjemahan", None)
                        if perlu_terjemahan(cfg["bahasa"]):
                            st.write("🌐 Menerjemahkan narasi ke Bahasa Indonesia...")
                            try:
                                data["terjemahan"] = terjemahkan(data["naskah"], cfg["bahasa"])
                                data["terjemahan_dari"] = data["naskah"]
                            except Exception as e:
                                st.write(f"⚠️ Terjemahan gagal ({e}), bisa diulang dengan tombol Terjemahkan.")
                        st.write("🔊 Membuat voice-over & merender preview...")
                        proses_suara_dan_preview(sid, segmen, cfg)
                        status.update(label=f"✅ {scene['judul']} selesai!", state="complete")
                except Exception as e:
                    st.error(f"Gagal: {e}")

            if scene["mode"] == "segmen":
                bantuan = "Format per baris: `detik | teks`. Ubah detik agar narasi pas dengan momen di video."
            else:
                bantuan = "Edit naskah bila perlu, lalu buat ulang suaranya."
            naskah = st.text_area("📝 Naskah scene ini", value=data.get("naskah", ""),
                                  key=f"naskah_{sid}_{data.get('ver', 0)}", height=180, help=bantuan)
            data["naskah"] = naskah

            if st.button("🔊 Buat ulang suara dari naskah ini", key=f"suara_{sid}", use_container_width=True,
                         disabled=not naskah.strip()):
                segmen = teks_ke_segmen(scene, naskah)
                if not segmen:
                    st.error("Naskah kosong atau formatnya tidak terbaca.")
                else:
                    with st.spinner("Membuat suara & preview..."):
                        try:
                            proses_suara_dan_preview(sid, segmen, cfg)
                        except Exception as e:
                            st.error(f"Gagal: {e}")

            bahasa_naskah = data.get("bahasa", cfg["bahasa"])
            if naskah.strip() and perlu_terjemahan(bahasa_naskah):
                st.markdown("**🇮🇩 Terjemahan Bahasa Indonesia** (hanya untuk dibaca, tidak masuk ke suara)")
                basi = data.get("terjemahan") and data.get("terjemahan_dari") != naskah
                if data.get("terjemahan"):
                    st.info(data["terjemahan"])
                if basi:
                    st.caption("⚠️ Naskah sudah diubah setelah diterjemahkan. Klik Terjemahkan agar terjemahan ikut diperbarui.")
                if st.button("🌐 Terjemahkan naskah ini", key=f"tr_{sid}", use_container_width=True):
                    with st.spinner("Menerjemahkan..."):
                        try:
                            data["terjemahan"] = terjemahkan(naskah, bahasa_naskah)
                            data["terjemahan_dari"] = naskah
                            st.rerun()
                        except Exception as e:
                            st.error(f"Gagal menerjemahkan: {e}")

        if data.get("preview") and os.path.exists(data["preview"]):
            st.markdown("**Hasil scene (dengan voice-over)**")
            st.video(data["preview"])
            bagian_judul = scene["judul"].split("–", 1)[-1].strip()
            nama_dasar = f"Scene{nomor}_" + re.sub(r"[^0-9a-zA-Z]+", "_", bagian_judul).strip("_")
            d1, d2 = st.columns(2)
            with d1:
                with open(data["preview"], "rb") as f:
                    st.download_button(f"📥 Download Video Scene {nomor}", data=f.read(),
                                       file_name=f"{nama_dasar}.mp4", mime="video/mp4",
                                       key=f"dl_{sid}", use_container_width=True)
            with d2:
                isi_naskah = data.get("naskah", "")
                if data.get("terjemahan") and data.get("terjemahan_dari") == isi_naskah:
                    isi_naskah += "\n\n--- TERJEMAHAN BAHASA INDONESIA ---\n" + data["terjemahan"]
                st.download_button(f"📄 Download Naskah Scene {nomor}", data=isi_naskah,
                                   file_name=f"{nama_dasar}.txt", mime="text/plain",
                                   key=f"dlt_{sid}", use_container_width=True)
            if nomor < len(SCENES):
                st.caption(f"Lanjut ke Scene {nomor + 1} lewat pilihan scene di atas.")

    # --- VIDEO FULL (SCENE 1–5) ---
    st.subheader("3. 🎞️ Buat Video Full (gabungan Scene 1–5)")
    siap = [s["id"] for s in SCENES if data_scene(s["id"]).get("selesai")
            and data_scene(s["id"]).get("preview") and os.path.exists(data_scene(s["id"])["preview"])]
    st.markdown("  ".join(("✅ " if s["id"] in siap else "⬜ ") + f"Scene {i}" for i, s in enumerate(SCENES, 1)))

    if not siap:
        st.info("Selesaikan scene dulu (sampai ada hasil dengan voice-over), lalu gabungkan di sini jadi satu video utuh.")
    else:
        if len(siap) < len(SCENES):
            st.warning(f"Baru {len(siap)} dari {len(SCENES)} scene yang selesai. Video full tetap bisa dibuat dari "
                       "scene yang ada, atau selesaikan dulu scene lainnya.")
        pilih = st.multiselect("Scene yang digabung (urutan tetap Scene 1 → 5):", siap, default=siap,
                               format_func=lambda x: SCENE_BY_ID[x]["judul"], key="vf_scene")
        pilih = [s for s in SCENE_IDS if s in pilih]

        v1, v2, v3 = st.columns(3)
        with v1:
            transisi = st.selectbox("Transisi antar scene:", TRANSISI, key="vf_transisi")
            durasi_tr = st.slider("Durasi transisi (detik)", 0.2, 2.0, 0.6, 0.1, key="vf_dtr",
                                  disabled=transisi == TRANSISI[2])
        with v2:
            ukuran_opt = st.selectbox("Ukuran video:", list(UKURAN_FULL), key="vf_ukuran",
                                      help="Scene dengan ukuran/orientasi berbeda otomatis disamakan.")
            mode_isi = st.selectbox("Bila ukuran scene berbeda:", MODE_ISI, key="vf_isi")
        with v3:
            fade_ujung = st.checkbox("Fade in di awal & fade out di akhir", value=True, key="vf_fade")
            musik_up = st.file_uploader("🎵 Musik latar (opsional)", type=["mp3", "wav", "m4a", "aac", "ogg"],
                                        key="vf_musik",
                                        help="Diulang otomatis bila lebih pendek dari video. Pakai musik bebas royalti.")
            vol_musik = st.slider("Volume musik latar", 0.0, 1.0, 0.12, 0.01, key="vf_volmusik",
                                  disabled=musik_up is None, help="Kecil saja (0.08–0.15) agar voice-over tetap jelas.")

        musik_path, tanda_musik = simpan_musik(musik_up, "musik_latar", "vf_musik_tanda")

        opsi = {"transisi": transisi, "durasi_transisi": durasi_tr, "ukuran": ukuran_opt, "mode_isi": mode_isi,
                "fade_awal_akhir": fade_ujung, "vol_musik": vol_musik if musik_path else 0, "musik": tanda_musik}
        tanda_vf = tanda_video_full(pilih, opsi)

        perkiraan = sum(data_scene(s)["info"]["durasi"] for s in pilih)
        if transisi == TRANSISI[0] and len(pilih) > 1:
            perkiraan -= durasi_tr * (len(pilih) - 1)
        if pilih:
            st.caption(f"Perkiraan durasi video full: ±{format_waktu(perkiraan)} · Render bisa memakan beberapa menit "
                       "untuk video panjang/resolusi tinggi.")

        if st.button("🎬 Render Video Full", type="primary", use_container_width=True, disabled=not pilih):
            try:
                with st.spinner(f"Menggabungkan {len(pilih)} scene & merender video full..."):
                    hasil = render_video_full(pilih, opsi, musik_path)
                lama = (st.session_state.get("video_full") or {}).get("path")
                if lama and lama != hasil["path"] and os.path.exists(lama):
                    os.remove(lama)
                hasil["tanda"] = tanda_vf
                st.session_state.video_full = hasil
                st.success("✅ Video full selesai!")
            except Exception as e:
                st.error(f"Gagal merender video full: {e}")

        vf = st.session_state.get("video_full")
        if vf and os.path.exists(vf.get("path", "")):
            if vf.get("tanda") != tanda_vf:
                st.warning("⚠️ Ada scene atau pengaturan yang berubah sejak video full terakhir dirender. "
                           "Klik Render Video Full lagi agar hasilnya ikut diperbarui.")
            st.video(vf["path"])
            st.caption(f"Durasi {format_waktu(vf['durasi'])} · {vf['ukuran'][0]}x{vf['ukuran'][1]}")
            f1, f2 = st.columns(2)
            with f1:
                with open(vf["path"], "rb") as f:
                    st.download_button("📥 Download Video Full (.mp4)", data=f.read(), file_name="Video_Full.mp4",
                                       mime="video/mp4", key="dl_full", use_container_width=True)
            with f2:
                semua_naskah = naskah_semua_scene()
                st.download_button("📄 Download Naskah Lengkap (.txt)", data=semua_naskah or "-",
                                   file_name="Naskah_Video_Full.txt", mime="text/plain", key="dlt_full",
                                   use_container_width=True)
            st.markdown("**Chapters YouTube** (timestamp asli, otomatis dipakai di deskripsi bagian 4):")
            st.code(teks_chapters(), language=None)

# --- JUDUL, DESKRIPSI & TAG ---
st.subheader(("3." if mode_auto() else "4.") + " Judul, Deskripsi & Tag YouTube (seluruh video)")
selesai = [s["judul"] for s in SCENES if scene_selesai(s["id"])]
if not selesai:
    st.info("Proses video dulu (minimal satu scene punya naskah). Hasil terbaik bila semua scene sudah selesai.")
else:
    belum = [s["judul"] for s in SCENES if not scene_selesai(s["id"])]
    if belum:
        st.caption("Belum selesai (tidak ikut dipertimbangkan): " + ", ".join(belum))
    bahasa_meta = st.selectbox("Bahasa judul/deskripsi/tag:",
                               ["Bahasa Inggris (disarankan untuk global)", "Bahasa Indonesia",
                                "Inggris + Indonesia (bilingual)"])
    if st.button("✨ Buat Judul, Deskripsi & Tag", use_container_width=True):
        with st.spinner("AI menyusun metadata dari seluruh naskah..."):
            try:
                st.session_state.meta = buat_metadata(cfg, bahasa_meta)
            except Exception as e:
                st.error(f"Gagal: {e}")

meta = st.session_state.get("meta")
if meta:
    ada_tr = not meta.get("bahasa", "").startswith("Bahasa Indonesia")
    st.markdown("**Pilihan judul** (salin dengan ikon di pojok kanan kotak). Thumbnail hanya dibuat untuk "
                "judul yang kamu pilih lewat tombol **Create thumbnail**.")
    g1, g2 = st.columns(2)
    with g1:
        gaya_thumb = st.selectbox("🎨 Gaya thumbnail:", GAYA_THUMB, key="th_gaya",
                                  help="Pro = headline miring besar, kartu BEFORE miring, panah melengkung, "
                                       "nama subjek & filmstrip. Simpel = teks besar di samping gambar.")
    with g2:
        logo_up = st.file_uploader("Logo channel (opsional, untuk gaya Pro)", type=["png", "jpg", "jpeg", "webp"],
                                   key="th_logo", help="Tampil sebagai badge bulat di kanan atas thumbnail.")
    logo_path, _ = simpan_musik(logo_up, "logo_channel", "th_logo_tanda")  # simpan file upload (fungsi umum)
    thumbs = st.session_state.setdefault("thumbs", {})
    for i, j in enumerate(meta["judul"]):
        st.code(j, language=None)
        arti = meta.get("tr_judul", [])[i] if ada_tr and i < len(meta.get("tr_judul", [])) else ""
        st.caption(f"{len(j)} karakter" + (f" · 🇮🇩 Artinya: {arti}" if arti else ""))

        kk = hashlib.md5(j.encode("utf-8")).hexdigest()[:8]
        th = thumbs.get(j)
        if not th or not os.path.exists(th.get("path", "")):
            if st.button("🖼️ Create thumbnail", key=f"th_buat_{kk}"):
                with st.spinner("AI memilih gambar terbaik & menyusun desain thumbnail..."):
                    try:
                        simpan_thumbnail(j, buat_thumbnail(j, cfg, gaya=gaya_thumb, logo_path=logo_path))
                        st.rerun()
                    except Exception as e:
                        st.error(f"Gagal membuat thumbnail: {e}")
            continue

        ds = th["desain"]
        pro = ds.get("gaya") == "pro"
        t1, t2 = st.columns([3, 2])
        with t1:
            st.image(th["path"], caption=f"Thumbnail judul {i + 1} · {'Pro' if pro else 'Simpel'} · 1280x720",
                     use_container_width=True)
        with t2:
            with open(th["path"], "rb") as f:
                st.download_button("📥 Download Thumbnail (.jpg)", data=f.read(),
                                   file_name=f"Thumbnail_Judul_{i + 1}.jpg", mime="image/jpeg",
                                   key=f"th_dl_{kk}", use_container_width=True)
            if st.button("🎲 Buat ulang dengan AI (gaya terpilih)", key=f"th_ulang_{kk}", use_container_width=True):
                with st.spinner("AI merancang ulang thumbnail..."):
                    try:
                        simpan_thumbnail(j, buat_thumbnail(j, cfg, gaya=gaya_thumb, logo_path=logo_path))
                        st.rerun()
                    except Exception as e:
                        st.error(f"Gagal: {e}")
            if st.button("🗑️ Hapus thumbnail", key=f"th_hapus_{kk}", use_container_width=True):
                if os.path.exists(th["path"]):
                    os.remove(th["path"])
                thumbs.pop(j, None)
                st.rerun()

        with st.expander("✏️ Ubah teks / gambar / warna thumbnail (tanpa AI)"):
            vk = f"{kk}_{os.path.basename(th['path'])[10:16]}"  # key baru tiap versi → isian ikut hasil terbaru
            frames = (st.session_state.get("thumb_frames") or {}).get("paths", [])
            maks = max(0, len(frames) - 1)
            if frames:
                st.image(frames, width=110, caption=[f"#{n}" for n in range(len(frames))])
            e1, e2 = st.columns(2)
            if pro:
                with e1:
                    headline_b = st.text_input("Headline (pakai → untuk panah)", ds["headline"], key=f"th_h_{vk}")
                    sorot_b = st.text_input("Kata berwarna aksen", ds["sorot"], key=f"th_s_{vk}")
                    judul_b = st.text_input("Nama subjek (kiri bawah)", ds["judul_bawah"], key=f"th_jb_{vk}")
                    sub_b = st.text_input("Pita keterangan", ds["sub_bawah"], key=f"th_sb_{vk}")
                    label_b = st.text_input("Label kartu kecil", ds["label_inset"], key=f"th_l_{vk}")
                with e2:
                    utama_b = st.number_input("Nomor gambar utama", 0, maks, int(ds["gambar_utama"]), key=f"th_u_{vk}")
                    before_b = st.number_input("Nomor gambar kartu kecil (-1 = tanpa kartu & panah)", -1, maks,
                                               int(ds["gambar_before"]), key=f"th_b_{vk}")
                    film_b = st.text_input("Filmstrip (nomor gambar, maks 3, mis. 2, 5, 9)",
                                           ", ".join(str(n) for n in ds["filmstrip"]), key=f"th_f_{vk}")
                    posisi_b = st.radio("Posisi kartu kecil", ["kiri", "kanan"], horizontal=True,
                                        index=0 if ds["posisi_inset"] == "kiri" else 1, key=f"th_p_{vk}")
                    warna_b = st.color_picker("Warna aksen", ds["warna"], key=f"th_w_{vk}")
                baru = {"gaya": "pro", "headline": headline_b, "sorot": sorot_b, "judul_bawah": judul_b,
                        "sub_bawah": sub_b, "label_inset": label_b, "gambar_utama": utama_b,
                        "gambar_before": before_b, "filmstrip": film_b, "posisi_inset": posisi_b, "warna": warna_b}
            else:
                with e1:
                    teks_b = st.text_input("Teks thumbnail", ds["teks"], key=f"th_t_{vk}")
                    sorot_b = st.text_input("Kata berwarna aksen", ds["sorot"], key=f"th_s_{vk}")
                    gambar_b = st.number_input("Nomor gambar", 0, maks, int(ds["gambar"]), key=f"th_g_{vk}")
                with e2:
                    posisi_b = st.radio("Posisi teks", ["kiri", "kanan"], horizontal=True,
                                        index=0 if ds["posisi"] == "kiri" else 1, key=f"th_p_{vk}")
                    warna_b = st.color_picker("Warna aksen", ds["warna"], key=f"th_w_{vk}")
                baru = {"gaya": "simpel", "gambar": gambar_b, "teks": teks_b, "sorot": sorot_b,
                        "posisi": posisi_b, "warna": warna_b}
            if st.button("✅ Terapkan perubahan", key=f"th_apply_{vk}", use_container_width=True):
                try:
                    simpan_thumbnail(j, buat_thumbnail(j, cfg, baru, logo_path=logo_path))
                    st.rerun()
                except Exception as e:
                    st.error(f"Gagal: {e}")
    st.markdown("**Deskripsi**")
    st.code(meta["deskripsi"], language=None)
    if ada_tr and meta.get("tr_deskripsi"):
        with st.expander("🇮🇩 Lihat terjemahan deskripsi"):
            st.write(meta["tr_deskripsi"])
    st.markdown(f"**Tag** ({len(meta['tags'])} tag, {len(', '.join(meta['tags']))} karakter, siap tempel di YouTube Studio)")
    st.code(", ".join(meta["tags"]), language=None)
    isi_txt = ("JUDUL (pilih salah satu):\n" + "\n".join(f"- {j}" for j in meta["judul"])
               + "\n\nDESKRIPSI:\n" + meta["deskripsi"]
               + "\n\nTAG:\n" + ", ".join(meta["tags"]) + "\n")
    if ada_tr and (meta.get("tr_judul") or meta.get("tr_deskripsi")):
        isi_txt += ("\n--- TERJEMAHAN BAHASA INDONESIA (hanya untuk dibaca) ---\nJudul:\n"
                    + "\n".join(f"- {j}" for j in meta.get("tr_judul", []))
                    + "\n\nDeskripsi:\n" + meta.get("tr_deskripsi", "") + "\n")
    st.download_button("📄 Download Judul, Deskripsi & Tag (.txt)", data=isi_txt,
                       file_name="Metadata_YouTube.txt", mime="text/plain", use_container_width=True)

# --- BERSIHKAN (manual, agar hasil tidak hilang saat tombol download diklik) ---
st.divider()
if st.button("🧹 Mulai proyek baru (hapus semua file sesi ini)"):
    shutil.rmtree(st.session_state.get("workdir", ""), ignore_errors=True)
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.cache_data.clear()
    st.rerun()
