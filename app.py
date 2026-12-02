import os
import re
import json
import time
import uuid
import shutil
import asyncio
import tempfile

import streamlit as st
import google.generativeai as genai
import edge_tts
from moviepy.editor import (  # butuh moviepy 1.x (pin: moviepy==1.0.3)
    VideoFileClip,
    AudioFileClip,
    CompositeAudioClip,
)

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


# --- JUDUL, DESKRIPSI & TAG (seluruh video) ---
BATAS_TAG = 480  # YouTube membatasi total tag ±500 karakter


def naskah_semua_scene():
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


def buat_metadata(cfg, bahasa_meta):
    _, niche_seo, ekstra = konteks_niche(cfg)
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
  "Chapters" dengan perkiraan timestamp per scene dimulai 0:00, pertanyaan ajakan komentar, dan
  ajakan subscribe. Tanpa link palsu.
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


# --- TERJEMAHAN KE BAHASA INDONESIA (untuk memahami narasi non-Indonesia) ---
def perlu_terjemahan(bahasa):
    return bahasa != "Bahasa Indonesia"


def terjemahkan(teks, bahasa_asal):
    prompt = f"""Terjemahkan teks {bahasa_asal} berikut ke Bahasa Indonesia yang natural dan mudah dipahami.
Pertahankan nama produk/tempat dan istilah khas niche/komunitas apa adanya, boleh beri penjelasan singkat
dalam kurung bila istilahnya sulit.
Bila ada baris berformat "angka | teks", pertahankan angka dan tanda | persis sama, terjemahkan teksnya saja.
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


# =================== UI ===================
st.title("🎬 Zar's Video Automator Pro")
st.markdown("Automasi video **per scene** untuk niche apa pun: upload → AI analisis → AI menulis cerita → "
            "voice-over → download per scene (gabungkan di CapCut dsb.).")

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
        if st.button("🔄 Deteksi ulang di scene berikutnya"):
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

# --- JUDUL, DESKRIPSI & TAG ---
st.subheader("3. Judul, Deskripsi & Tag YouTube (seluruh video)")
selesai = [s["judul"] for s in SCENES if data_scene(s["id"]).get("selesai")]
if not selesai:
    st.info("Selesaikan minimal satu scene dulu. Hasil terbaik bila semua scene sudah selesai.")
else:
    belum = [s["judul"] for s in SCENES if not data_scene(s["id"]).get("selesai")]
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
    st.markdown("**Pilihan judul** (salin dengan ikon di pojok kanan kotak):")
    for i, j in enumerate(meta["judul"]):
        st.code(j, language=None)
        arti = meta.get("tr_judul", [])[i] if ada_tr and i < len(meta.get("tr_judul", [])) else ""
        st.caption(f"{len(j)} karakter" + (f" · 🇮🇩 Artinya: {arti}" if arti else ""))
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
