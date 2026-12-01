import os
import json
import time
import uuid
import shutil
import asyncio
import tempfile

import streamlit as st
import google.generativeai as genai
import edge_tts
from moviepy.editor import (
    VideoFileClip,
    AudioFileClip,
    CompositeAudioClip,
    concatenate_videoclips,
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
KATA_PER_DETIK = 2.3  # perkiraan kecepatan bicara TTS Indonesia
VOICE_MAP = {"Pria (Ardi)": "id-ID-ArdiNeural", "Wanita (Gadis)": "id-ID-GadisNeural"}

# --- DEFINISI SCENE ---
# mode "narasi" = satu narasi utuh; mode "segmen" = narasi dipecah per momen (detik) agar sinkron dengan gerakan
SCENES = [
    {
        "id": "s1", "judul": "Scene 1 – Opening", "mode": "narasi",
        "tugas": "Buka video dengan hook yang menarik dalam 1–2 kalimat pertama, perkenalkan mobil yang terlihat "
                 "dan bangun rasa penasaran penonton. Sapa penonton/channel bila diminta di instruksi tambahan.",
    },
    {
        "id": "s2", "judul": "Scene 2 – Exterior Review", "mode": "narasi",
        "tugas": "Ulas tampilan luar mobil: bentuk bodi, proporsi, warna, livery/tampo, lampu, velg dan ban. "
                 "Hanya sebut yang benar-benar terlihat di video.",
    },
    {
        "id": "s3", "judul": "Scene 3 – Detail Review", "mode": "narasi",
        "tugas": "Narasikan detail kecil yang terlihat jelas di video (interior, mesin, emblem, baris tulisan, "
                 "kualitas cat, baut, bagian bawah, dsb). JANGAN mengarang detail yang tidak tampak.",
    },
    {
        "id": "s4", "judul": "Scene 4 – Action", "mode": "segmen",
        "tugas": "Narasikan gerakan mobil sesuai urutan waktunya (melaju, berbelok, berhenti, berputar, close-up "
                 "bergerak, dsb). Setiap segmen harus jatuh tepat di detik gerakan itu terjadi.",
    },
    {
        "id": "s5", "judul": "Scene 5 – Closing", "mode": "narasi",
        "tugas": "Tutup cerita: rangkum kesan utama dari scene-scene sebelumnya, beri kesimpulan/penilaian singkat, "
                 "dan ajakan (like, subscribe, komentar) bila sesuai tujuan video.",
    },
]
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
    maks_kata = max(5, int(durasi * KATA_PER_DETIK))
    if scene["mode"] == "segmen":
        format_output = (
            'Keluarkan HANYA JSON array: [{"mulai": <detik, angka>, "teks": "<narasi>"}]. '
            f'"mulai" = detik saat gerakan yang dinarasikan terjadi (0 sampai {durasi:.1f}). '
            f"Tiap segmen pendek (maks 12 kata), urut waktu, total maks {maks_kata} kata."
        )
    else:
        format_output = f"HANYA output teks narasi tanpa judul, label, atau tanda kutip. Maksimal {maks_kata} kata."

    prompt = f"""Kamu adalah narator video "{cfg['kategori']}" tentang mobil.
Video ini adalah bagian: {scene['judul']}.
Tugas bagian ini: {scene['tugas']}
Bahasa: {cfg['bahasa']}. Gaya bicara: {cfg['gaya']}. Durasi klip: {durasi:.1f} detik.
Instruksi tambahan dari pengguna: {cfg['instruksi'] or '-'}

Cerita di scene sebelumnya (lanjutkan alurnya dengan mulus, jangan mengulang kalimat yang sama):
{ringkasan_cerita_sebelumnya(scene['id'])}

{format_output}"""

    f = upload_ke_gemini(video_path)
    try:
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


def sesuaikan_ukuran(clip, target):
    """Muat clip ke ukuran target (letterbox hitam) agar semua scene bisa disambung."""
    tw, th = target
    w, h = clip.size
    if (w, h) == (tw, th):
        return clip
    skala = min(tw / w, th / h)
    nw, nh = int(w * skala) // 2 * 2, int(h * skala) // 2 * 2
    return clip.resize(newsize=(nw, nh)).on_color(size=(tw, th), color=(0, 0, 0), pos="center")


def gabung_semua(sids, vol_asli):
    tutup, clips = [], []
    try:
        for sid in sids:
            c, t = rakit_scene(data_scene(sid), vol_asli)
            tutup += t
            clips.append(c)
        target, fps = tuple(clips[0].size), clips[0].fps
        clips = [sesuaikan_ukuran(c, target) for c in clips]
        final = concatenate_videoclips(clips, method="chain")
        out = os.path.join(folder_kerja(), f"final_{uuid.uuid4().hex[:6]}.mp4")
        tulis_video(final, out, fps)
        return out
    finally:
        tutup_semua(tutup)


def proses_suara_dan_preview(sid, segmen, cfg):
    data = data_scene(sid)
    data["segmen"] = segmen
    data["audio"] = buat_audio_scene(sid, segmen, data["info"]["durasi"], VOICE_MAP[cfg["voice"]])
    render_preview_scene(sid, cfg["vol_asli"])
    data["selesai"] = True


# =================== UI ===================
st.title("🎬 Zar's Video Automator Pro")
st.markdown("Automasi video **per scene**: upload → AI analisis → AI menulis cerita → voice-over, lalu gabungkan.")

# --- PENGATURAN GLOBAL (berlaku untuk semua scene) ---
st.subheader("1. Pengaturan Konten")
c1, c2, c3 = st.columns(3)
with c1:
    voice_opt = st.selectbox("Pilih Karakter Suara:", list(VOICE_MAP))
    gaya = st.selectbox("Gaya Bicara:", ["Energetik/Semangat", "Ceria/Friendly", "Dramatis", "Deep/Filosofis",
                                          "Formal/Profesional", "Santai/Conversational", "Otoriter/Tegas",
                                          "Persuasif (Sales)", "Misterius/Suspense", "Sarkas/Lucu"])
with c2:
    bahasa = st.selectbox("Pilih Bahasa:", ["Bahasa Indonesia", "Bahasa Sunda", "Bahasa Jawa", "Bahasa Inggris"])
    kategori = st.selectbox("Tujuan Video:", ["Review Produk (Detail)", "Fakta Unik", "Soft Sell (Showcase)",
                                              "Hard Sell (Persuasif)", "Cinematic Showcase", "Storytelling/Bercerita",
                                              "Stand Up Comedy/Parodi", "Motivasi & Inspirasi",
                                              "Menjawab Pertanyaan (Q&A)", "Opini atau Reaksi (Reaction)",
                                              "Klarifikasi", "Ucapan Terima Kasih (Appreciation)",
                                              "Hunting/Daily Vlog"])
with c3:
    vol_asli = st.slider("Volume suara asli video", 0.0, 1.0, 0.0, 0.05,
                         help="0 = suara asli dibisukan, hanya voice-over.")
instruksi_user = st.text_area("✍️ Instruksi Tambahan (Opsional):",
                              placeholder="Contoh: Sebutkan 'Gaskeun', mention channel 'Zar Diecast'...")

cfg = {"voice": voice_opt, "gaya": gaya, "bahasa": bahasa, "kategori": kategori,
       "instruksi": instruksi_user, "vol_asli": vol_asli}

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
                    st.write("🔊 Membuat voice-over & merender preview...")
                    proses_suara_dan_preview(sid, segmen, cfg)
                    status.update(label=f"✅ {scene['judul']} selesai!", state="complete")
            except Exception as e:
                st.error(f"Gagal: {e}")

        if scene["mode"] == "segmen":
            bantuan = "Format per baris: `detik | teks`. Ubah detik agar narasi pas dengan gerakan mobil."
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

    if data.get("preview") and os.path.exists(data["preview"]):
        st.markdown("**Hasil scene (dengan voice-over)**")
        st.video(data["preview"])
        nama_dasar = f"Scene{nomor}_{scene['judul'].split('–')[1].strip().replace(' ', '_')}"
        d1, d2 = st.columns(2)
        with d1:
            with open(data["preview"], "rb") as f:
                st.download_button(f"📥 Download Video Scene {nomor}", data=f.read(),
                                   file_name=f"{nama_dasar}.mp4", mime="video/mp4",
                                   key=f"dl_{sid}", use_container_width=True)
        with d2:
            st.download_button(f"📄 Download Naskah Scene {nomor}", data=data.get("naskah", ""),
                               file_name=f"{nama_dasar}.txt", mime="text/plain",
                               key=f"dlt_{sid}", use_container_width=True)
        if nomor < len(SCENES):
            st.caption(f"Lanjut ke Scene {nomor + 1} lewat pilihan scene di atas.")

# --- GABUNGKAN ---
st.subheader("3. Gabungkan Scene")
siap = [s["id"] for s in SCENES if data_scene(s["id"]).get("selesai")]
if not siap:
    st.info("Belum ada scene yang selesai.")
dipilih = st.multiselect("Scene yang digabung (urutan mengikuti nomor scene):", siap, default=siap,
                         format_func=lambda x: SCENE_BY_ID[x]["judul"])
dipilih = [s["id"] for s in SCENES if s["id"] in dipilih]

if st.button("🚀 GENERATE FINAL VIDEO", use_container_width=True, disabled=not dipilih):
    with st.spinner(f"Menggabungkan {len(dipilih)} scene..."):
        try:
            lama = st.session_state.get("final")
            if lama and os.path.exists(lama):
                os.remove(lama)
            st.session_state.final = gabung_semua(dipilih, vol_asli)
        except Exception as e:
            st.error(f"Gagal menggabungkan: {e}")

final = st.session_state.get("final")
if final and os.path.exists(final):
    st.success("Berhasil! Silakan cek hasil di bawah:")
    st.video(final)
    with open(final, "rb") as f:
        st.download_button("📥 Download Video Final", data=f.read(),
                           file_name=f"ZarAI_{int(time.time())}.mp4", mime="video/mp4")

# --- BERSIHKAN (manual, agar hasil tidak hilang saat tombol download diklik) ---
st.divider()
if st.button("🧹 Mulai proyek baru (hapus semua file sesi ini)"):
    shutil.rmtree(st.session_state.get("workdir", ""), ignore_errors=True)
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.cache_data.clear()
    st.rerun()
