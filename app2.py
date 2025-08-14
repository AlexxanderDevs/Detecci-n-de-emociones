# app2.py
import base64, json, time, requests, streamlit as st
from streamlit_mic_recorder import mic_recorder

st.set_page_config(page_title="Transcribe + Polly", layout="wide")

# TU API (con el prefijo /streamlit-api)
API_BASE = "https://yu626p110m.execute-api.us-east-1.amazonaws.com/default/streamlit-api".rstrip("/")

POLLY_URL   = f"{API_BASE}/polly-tts"
TR_START    = f"{API_BASE}/transcribe/start"
TR_STATUS   = f"{API_BASE}/transcribe/status"
S3_PRESIGN  = f"{API_BASE}/s3/presign"

REQ_TIMEOUT = (10, 120)
POLL_SEC, POLL_MAX_S = 2, 120

st.title("🎤 Streamlit + Amazon Transcribe + Amazon Polly")

col_left, col_right = st.columns(2, gap="large")

# ============= IZQUIERDA: STT =============
with col_left:
    st.subheader("Habla → Texto (Transcribe)")

    # 1) Grabar en WAV para máxima compatibilidad
    rec = mic_recorder(
        start_prompt="🎙️ Grabar",
        stop_prompt="⏹️ Detener",
        just_once=False,
        format="wav",        # <--- WAV, no mp3
        key="recorder"
    )

    # 2) Al soltar "Detener", rec es un dict con {"bytes": ..., "sample_rate": ...}
    if rec and isinstance(rec, dict) and rec.get("bytes"):
        st.session_state["rec_bytes"] = rec["bytes"]
        st.session_state["rec_mime"]  = "audio/wav"
        st.success(f"Audio capturado: {len(rec['bytes'])} bytes")
        st.audio(rec["bytes"], format="audio/wav")

    st.caption("o")

    # 3) Subir archivo como alternativa
    up = st.file_uploader("Sube un audio (wav/mp3/m4a)", type=["wav", "mp3", "m4a"])
    if up:
        st.session_state["rec_bytes"] = up.read()
        st.session_state["rec_mime"]  = up.type or "application/octet-stream"
        st.success(f"Archivo cargado: {up.name} ({len(st.session_state['rec_bytes'])} bytes)")
        st.audio(st.session_state["rec_bytes"])

    lang  = st.selectbox("Idioma", ["es-ES", "es-US", "en-US"], index=0)

    if st.button("⬆️ Subir & Transcribir", type="primary"):
        audio_data = st.session_state.get("rec_bytes")
        mime       = st.session_state.get("rec_mime")

        if not audio_data:
            st.error("Primero graba o sube un audio.")
            st.stop()

        # 1) Presign (usa extensión acorde al MIME)
        ts = int(time.time())
        if mime == "audio/wav":
            filename = f"audio_{ts}.wav"
        elif mime == "audio/mpeg":
            filename = f"audio_{ts}.mp3"
        elif mime in ("audio/mp4", "audio/x-m4a"):
            filename = f"audio_{ts}.m4a"
        else:
            filename = f"audio_{ts}.bin"  # fallback

        try:
            r = requests.post(S3_PRESIGN, json={"filename": filename, "content_type": mime}, timeout=REQ_TIMEOUT)
            r.raise_for_status()
            pres = r.json()
            upload_url, s3_key = pres["upload_url"], pres["s3_key"]
        except Exception as e:
            st.error(f"Error solicitando presigned URL: {e}")
            st.stop()

        # 2) Subir a S3
        try:
            r2 = requests.put(upload_url, data=audio_data, headers={"Content-Type": mime}, timeout=REQ_TIMEOUT)
            if r2.status_code not in (200, 204):
                st.error(f"Falló subida a S3: {r2.status_code} {r2.text}")
                st.stop()
        except Exception as e:
            st.error(f"Error subiendo a S3: {e}")
            st.stop()

        st.success(f"Archivo subido a S3: {s3_key}")

        # 3) Iniciar Transcribe (mostrar cuerpo si falla)
        try:
            r3 = requests.post(TR_START, json={"s3_key": s3_key, "language_code": lang}, timeout=REQ_TIMEOUT)
            if r3.status_code >= 400:
                st.error(f"No se pudo iniciar Transcribe ({r3.status_code}): {r3.text}")
                st.stop()
            job_name = r3.json().get("job_name")
        except Exception as e:
            st.error(f"No se pudo iniciar Transcribe: {e}")
            st.stop()

        # 4) Polling
        with st.status("Transcribiendo…", expanded=True) as status:
            start_ts = time.time()
            transcript_text = None
            while True:
                try:
                    rs = requests.get(TR_STATUS, params={"job_name": job_name}, timeout=REQ_TIMEOUT)
                    if rs.status_code >= 400:
                        st.error(f"Error consultando estado ({rs.status_code}): {rs.text}")
                        break
                    data = rs.json()
                    st.write(f"Estado: {data.get('status')}")
                    if data.get("status") == "COMPLETED":
                        transcript_text = data.get("transcript_text")
                        break
                    if data.get("status") == "FAILED":
                        st.error(f"Transcribe falló: {data.get('failure_reason')}")
                        break
                except Exception as e:
                    st.error(f"Error consultando estado: {e}")
                    break

                if time.time() - start_ts > POLL_MAX_S:
                    st.warning("Tiempo de espera agotado.")
                    break
                time.sleep(POLL_SEC)

            if transcript_text:
                status.update(label="✅ Transcripción lista", state="complete")
                st.text_area("Transcripción (editable)", value=transcript_text, height=220, key="transcribed_text_ready")
            else:
                status.update(label="⏳ Transcripción no lista / fallida", state="error")

# ============= DERECHA: TTS =============
with col_right:
    st.subheader("Texto → Habla (Polly)")

    default_text = st.session_state.get("transcribed_text_ready") or "Hola, esto es una prueba con Amazon Polly."
    text = st.text_area("Texto:", value=default_text, height=230, key="tts_text")

    voice = st.selectbox("Voz", ["Camila", "Lucia", "Mia", "Conchita", "Enrique"], index=0)
    engine = st.selectbox("Motor", ["neural", "standard"], index=0)

    c1, c2 = st.columns(2)
    with c1:
        play_clicked = st.button("🔊 Reproducir", type="primary")
    with c2:
        download_clicked = st.button("⬇️ Generar y descargar MP3")

    def synthesize(t: str):
        try:
            resp = requests.post(POLLY_URL, json={"text": t, "voice": voice, "engine": engine}, timeout=REQ_TIMEOUT)
            if resp.status_code >= 400:
                st.error(f"Error en Polly ({resp.status_code}): {resp.text}")
                return None
        except Exception as e:
            st.error(f"Error en Polly: {e}")
            return None

        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "audio" in ctype:
            return resp.content

        payload = None
        try:
            j = resp.json()
            payload = j.get("body", j.get("audio"))
            if isinstance(payload, dict):
                payload = payload.get("data")
        except Exception:
            payload = resp.text

        if not payload:
            st.error("Respuesta sin audio.")
            return None

        try:
            return base64.b64decode(payload)
        except Exception:
            st.error("No se pudo decodificar el audio recibido.")
            return None

    if play_clicked or download_clicked:
        t = text.strip()
        if not t:
            st.error("Ingresa texto para sintetizar.")
        else:
            audio = synthesize(t)
            if audio:
                st.audio(audio, format="audio/mp3")
                if download_clicked:
                    st.download_button("Descargar MP3", data=audio, file_name="polly.mp3", mime="audio/mpeg")
