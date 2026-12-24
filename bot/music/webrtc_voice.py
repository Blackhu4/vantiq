"""
WebRTC voice client for Spacebar / Fosscord based instances (Meowcord, Dawgcord).

Spacebar's voice server only accepts the ``webrtc`` protocol in SELECT_PROTOCOL
(it closes UDP clients with "only webrtc protocol supported currently"), so
discord.py's built-in UDP ``VoiceClient`` hangs on IP discovery and times out.

This module implements :class:`discord.VoiceProtocol` on top of aiortc and speaks
the same signalling as the Discord browser client:

1. Gateway: VOICE_STATE_UPDATE / VOICE_SERVER_UPDATE (handled by discord.py).
2. Voice WS: HELLO -> IDENTIFY -> READY.
3. SELECT_PROTOCOL(webrtc) with a partial SDP offer -> SESSION_DESCRIPTION
   with a partial SDP answer (ICE-lite candidate, ICE credentials, DTLS fingerprint).
4. ICE + DTLS-SRTP via aiortc, then VIDEO(op 12) announcing our audio SSRC so the
   SFU publishes our track to the other channel members.

Playback mirrors discord.py's VoiceClient API (play/pause/resume/stop/is_playing/...)
so GuildMusicPlayer can use either implementation transparently.
"""

from __future__ import annotations

import asyncio
import fractions
import json
import logging
import queue
import re
import struct
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import aiohttp
import av
import discord
from aiortc import (
    RTCConfiguration,
    RTCPeerConnection,
    RTCRtpTransceiver,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack

try:
    import davey  # type: ignore

    HAS_DAVE = True
except ImportError:  # pragma: no cover - davey is in requirements.txt
    davey = None  # type: ignore[assignment]
    HAS_DAVE = False

if TYPE_CHECKING:
    from discord.channel import VocalGuildChannel
    from discord.types.voice import GuildVoiceState as GuildVoiceStatePayload
    from discord.types.voice import VoiceServerUpdate as VoiceServerUpdatePayload

logger = logging.getLogger("bot.music.webrtc")

# 20ms of 48kHz 16-bit stereo PCM, identical to discord.py's AudioSource contract
SAMPLE_RATE = 48000
CHANNELS = 2
SAMPLES_PER_FRAME = 960
FRAME_SIZE = SAMPLES_PER_FRAME * CHANNELS * 2
FRAME_DURATION = SAMPLES_PER_FRAME / SAMPLE_RATE
SILENCE = b"\x00" * FRAME_SIZE
TIME_BASE = fractions.Fraction(1, SAMPLE_RATE)

# Frames buffered between the FFmpeg reader thread and the WebRTC sender (~1s)
PREFETCH_FRAMES = 50

# Voice gateway opcodes (Spacebar src/webrtc/util/Constants.ts)
OP_IDENTIFY = 0
OP_SELECT_PROTOCOL = 1
OP_READY = 2
OP_HEARTBEAT = 3
OP_SESSION_DESCRIPTION = 4
OP_SPEAKING = 5
OP_HEARTBEAT_ACK = 6
OP_HELLO = 8
OP_VIDEO = 12
OP_CLIENT_DISCONNECT = 13

# DAVE (end-to-end encrypted voice) opcodes, identical to Discord's voice gateway v8
OP_DAVE_PREPARE_TRANSITION = 21
OP_DAVE_EXECUTE_TRANSITION = 22
OP_DAVE_TRANSITION_READY = 23
OP_DAVE_PREPARE_EPOCH = 24
OP_MLS_EXTERNAL_SENDER = 25
OP_MLS_KEY_PACKAGE = 26
OP_MLS_PROPOSALS = 27
OP_MLS_COMMIT_WELCOME = 28
OP_MLS_ANNOUNCE_COMMIT_TRANSITION = 29
OP_MLS_WELCOME = 30
OP_MLS_INVALID_COMMIT_WELCOME = 31

MAX_DAVE_PROTOCOL_VERSION = davey.DAVE_PROTOCOL_VERSION if HAS_DAVE else 0

TRANSPORT_CC_URI = "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01"
AUDIO_LEVEL_URI = "urn:ietf:params:rtp-hdrext:ssrc-audio-level"


class WebRTCVoiceError(discord.ClientException):
    """Raised when the WebRTC voice handshake fails."""


def build_voice_ws_url(endpoint: str) -> str:
    """Build the voice websocket URL exactly like discord.py does (``wss://{endpoint}/?v=8``).

    Spacebar endpoints usually contain a path, e.g. ``gateway.dawgcord.lol/voice``.
    """
    ep = endpoint.strip()
    scheme = "wss"
    for prefix, prefix_scheme in (("wss://", "wss"), ("https://", "wss"), ("ws://", "ws"), ("http://", "ws")):
        if ep.startswith(prefix):
            ep = ep[len(prefix):]
            scheme = prefix_scheme
            break
    ep = ep.rstrip("/")
    return f"{scheme}://{ep}/?v=8"


# =============================================================================
# SDP helpers
# =============================================================================

def _sdp_attr(sdp: str, name: str) -> str | None:
    match = re.search(rf"^a={re.escape(name)}:(.+?)\s*$", sdp, re.MULTILINE)
    return match.group(1) if match else None


def _local_offer_info(sdp: str) -> dict[str, Any]:
    """Extract ICE/DTLS/codec info from aiortc's full local offer."""
    ufrag = _sdp_attr(sdp, "ice-ufrag")
    pwd = _sdp_attr(sdp, "ice-pwd")

    fingerprint = None
    for match in re.finditer(r"^a=fingerprint:(\S+) (\S+)\s*$", sdp, re.MULTILINE):
        if match.group(1).lower() == "sha-256":
            fingerprint = f"sha-256 {match.group(2)}"
            break

    opus_match = re.search(r"^a=rtpmap:(\d+) opus/48000/2\s*$", sdp, re.MULTILINE | re.IGNORECASE)
    mid = _sdp_attr(sdp, "mid") or "0"

    if not ufrag or not pwd or not fingerprint or not opus_match:
        raise WebRTCVoiceError("A helyi WebRTC ajánlat hiányos (ICE/DTLS/Opus adatok nem találhatók).")

    return {
        "ufrag": ufrag,
        "pwd": pwd,
        "fingerprint": fingerprint,
        "opus_pt": int(opus_match.group(1)),
        "mid": mid,
    }


def _build_partial_offer(info: dict[str, Any]) -> str:
    """Build the Discord-browser style partial offer that Spacebar parses as ``"m=audio\\n" + sdp``."""
    pt = info["opus_pt"]
    lines = [
        "a=extmap-allow-mixed",
        f"a=ice-ufrag:{info['ufrag']}",
        f"a=ice-pwd:{info['pwd']}",
        "a=ice-options:trickle",
        f"a=fingerprint:{info['fingerprint']}",
        "a=setup:actpass",
        f"a=extmap:1 {AUDIO_LEVEL_URI}",
        f"a=extmap:3 {TRANSPORT_CC_URI}",
        f"a=rtpmap:{pt} opus/48000/2",
        f"a=fmtp:{pt} minptime=10;useinbandfec=1",
        f"a=rtcp-fb:{pt} transport-cc",
    ]
    return "\n".join(lines) + "\n"


def _parse_partial_answer(sdp: str) -> dict[str, Any]:
    """Parse Spacebar's partial answer (``m=audio PORT ICE/SDP`` + ICE/DTLS + one host candidate)."""
    ip: str | None = None
    port: int | None = None

    candidate = _sdp_attr(sdp, "candidate")
    if candidate:
        # "<foundation> <component> <transport> <priority/foundation> <address> <port> typ host"
        parts = candidate.split()
        if len(parts) >= 6:
            ip = parts[4]
            try:
                port = int(parts[5])
            except ValueError:
                port = None

    if ip is None:
        c_match = re.search(r"^c=IN IP4 (\S+)\s*$", sdp, re.MULTILINE)
        ip = c_match.group(1) if c_match else None
    if port is None:
        m_match = re.search(r"^m=audio (\d+)", sdp, re.MULTILINE)
        port = int(m_match.group(1)) if m_match else None

    fingerprint = _sdp_attr(sdp, "fingerprint")
    ufrag = _sdp_attr(sdp, "ice-ufrag")
    pwd = _sdp_attr(sdp, "ice-pwd")

    if not ip or not port or not fingerprint or not ufrag or not pwd:
        raise WebRTCVoiceError(f"Érvénytelen SESSION_DESCRIPTION SDP a hangszervertől: {sdp!r}")

    return {"ip": ip, "port": port, "fingerprint": fingerprint, "ufrag": ufrag, "pwd": pwd}


def _build_full_answer(remote: dict[str, Any], local: dict[str, Any]) -> str:
    """Turn Spacebar's partial answer into a complete SDP answer that aiortc accepts."""
    pt = local["opus_pt"]
    mid = local["mid"]
    ip = remote["ip"]
    port = remote["port"]
    lines = [
        "v=0",
        f"o=- {int(time.time())} 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        f"a=group:BUNDLE {mid}",
        "a=ice-lite",
        f"m=audio {port} UDP/TLS/RTP/SAVPF {pt}",
        f"c=IN {'IP6' if ':' in ip else 'IP4'} {ip}",
        f"a=mid:{mid}",
        "a=recvonly",
        "a=rtcp-mux",
        f"a=ice-ufrag:{remote['ufrag']}",
        f"a=ice-pwd:{remote['pwd']}",
        f"a=fingerprint:{remote['fingerprint']}",
        "a=setup:passive",
        f"a=rtpmap:{pt} opus/48000/2",
        f"a=fmtp:{pt} minptime=10;useinbandfec=1",
        f"a=candidate:1 1 udp 2130706431 {ip} {port} typ host",
        "a=end-of-candidates",
    ]
    return "\r\n".join(lines) + "\r\n"


# =============================================================================
# Playback
# =============================================================================

class _PlaybackSession:
    """Pulls PCM frames from a discord.AudioSource on a worker thread into a bounded buffer."""

    def __init__(
        self,
        source: discord.AudioSource,
        after: Callable[[Exception | None], Any] | None,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.source = source
        self._after = after
        self._loop = loop
        self.frames: queue.Queue[bytes | None] = queue.Queue(maxsize=PREFETCH_FRAMES)
        self.paused = False
        self.finished = False
        self.error: Exception | None = None
        self._stop_event = threading.Event()
        self._after_lock = threading.Lock()
        self._after_called = False
        self._thread = threading.Thread(target=self._reader, name="webrtc-audio-reader", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _reader(self) -> None:
        try:
            while not self._stop_event.is_set():
                data = self.source.read()
                if not data:
                    break
                if len(data) < FRAME_SIZE:
                    data = data + b"\x00" * (FRAME_SIZE - len(data))
                elif len(data) > FRAME_SIZE:
                    data = data[:FRAME_SIZE]
                if not self._put(data):
                    return
        except Exception as exc:
            if not self._stop_event.is_set():
                logger.exception("Hiba az audio forrás olvasása közben")
                self.error = exc
        # Signal end of stream to the sender
        self._put(None)

    def _put(self, item: bytes | None) -> bool:
        while not self._stop_event.is_set():
            try:
                self.frames.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def next_frame(self) -> bytes:
        """Called from the event loop for every 20ms packet."""
        if self.finished or self.paused:
            return SILENCE
        try:
            data = self.frames.get_nowait()
        except queue.Empty:
            return SILENCE  # buffer underrun, keep timing with silence
        if data is None:
            self.finish(self.error)
            return SILENCE
        return data

    def stop(self) -> None:
        self._stop_event.set()
        self.finish(None)

    def finish(self, error: Exception | None) -> None:
        """Mark playback as done and invoke ``after`` exactly once (like discord.py's AudioPlayer)."""
        self.finished = True
        self._stop_event.set()
        with self._after_lock:
            if self._after_called:
                return
            self._after_called = True

        def _cleanup_and_call_after() -> None:
            try:
                self.source.cleanup()
            except Exception:
                logger.debug("AudioSource cleanup hiba", exc_info=True)
            if self._after is not None:
                try:
                    self._after(error)
                except Exception:
                    logger.exception("Hiba az 'after' callback futtatásakor")

        # Source cleanup may block (process termination) - keep it off the event loop
        self._loop.run_in_executor(None, _cleanup_and_call_after)


class _BotAudioTrack(MediaStreamTrack):
    """aiortc audio track that paces 20ms frames from the voice client's playback session.

    The track encodes Opus itself and hands aiortc ready-made ``av.Packet`` objects, because
    DAVE end-to-end encryption has to be applied to the encoded Opus frame *before* it is
    packetised into RTP (aiortc then only packs and SRTP-protects it).
    """

    kind = "audio"

    def __init__(self, voice_client: WebRTCVoiceClient) -> None:
        super().__init__()
        self._voice_client = voice_client
        self._start: float | None = None
        self._timestamp = 0
        self._encoder = av.CodecContext.create("libopus", "w")
        self._encoder.bit_rate = 128000
        self._encoder.format = "s16"
        self._encoder.layout = "stereo"
        self._encoder.sample_rate = SAMPLE_RATE
        self._encoder.time_base = TIME_BASE
        self._encoder.options = {"application": "audio", "frame_duration": "20"}

    def _pcm_frame(self, pcm: bytes) -> av.AudioFrame:
        frame = av.AudioFrame(format="s16", layout="stereo", samples=SAMPLES_PER_FRAME)
        plane = frame.planes[0]
        if plane.buffer_size != len(pcm):
            pcm = pcm[: plane.buffer_size].ljust(plane.buffer_size, b"\x00")
        plane.update(pcm)
        frame.sample_rate = SAMPLE_RATE
        frame.pts = self._timestamp
        frame.time_base = TIME_BASE
        return frame

    async def recv(self) -> av.Packet:
        if self.readyState != "live":
            raise MediaStreamError

        while True:
            if self._start is None:
                self._start = time.monotonic()
            else:
                self._timestamp += SAMPLES_PER_FRAME
                wait = self._start + (self._timestamp / SAMPLE_RATE) - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                elif wait < -0.2:
                    # We fell behind (event loop stall); resync instead of bursting packets
                    self._start = time.monotonic() - (self._timestamp / SAMPLE_RATE)

            pcm = self._voice_client._next_pcm_frame()
            encoded = b"".join(bytes(p) for p in self._encoder.encode(self._pcm_frame(pcm)))
            if not encoded:
                continue  # encoder priming; keep pacing
            encoded = self._voice_client._encrypt_opus(encoded)
            packet = av.Packet(encoded)
            packet.pts = self._timestamp
            packet.time_base = TIME_BASE
            return packet


# =============================================================================
# Voice client
# =============================================================================

class WebRTCVoiceClient(discord.VoiceProtocol):
    """discord.VoiceProtocol implementation that streams audio over WebRTC (Spacebar voice)."""

    channel: VocalGuildChannel

    def __init__(self, client: discord.Client, channel: discord.abc.Connectable) -> None:
        super().__init__(client, channel)
        self.loop: asyncio.AbstractEventLoop = client.loop
        self.guild: discord.Guild = self.channel.guild

        self.session_id: str | None = None
        self.token: str | None = None
        self.endpoint: str | None = None
        self.self_deaf = False
        self.self_mute = False
        self._timeout = 30.0
        self._reconnect = True

        self._voice_state_event = asyncio.Event()
        self._voice_server_event = asyncio.Event()
        self._connect_lock = asyncio.Lock()

        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._heartbeat_interval = 30.0
        self._pc: RTCPeerConnection | None = None
        self._track: _BotAudioTrack | None = None
        self._transceiver: RTCRtpTransceiver | None = None
        self._ice_connected = asyncio.Event()
        self.ssrc: int | None = None

        self._playback: _PlaybackSession | None = None
        self._speaking = False
        self._closing = False
        self._cleaned_up = False
        self._reconnect_task: asyncio.Task[None] | None = None

        # DAVE end-to-end encryption state (mirrors discord.py's VoiceConnectionState)
        self.dave_session: Any = None
        self.dave_protocol_version = 0
        self._dave_pending_transitions: dict[int, int] = {}
        self._dave_downgraded = False

    # ------------------------------------------------------------------
    # discord.VoiceProtocol hooks
    # ------------------------------------------------------------------

    @property
    def user(self) -> discord.ClientUser:
        user = self.client.user
        assert user is not None
        return user

    async def on_voice_state_update(self, data: GuildVoiceStatePayload, /) -> None:
        self.session_id = data["session_id"]
        channel_id = data.get("channel_id")

        if channel_id is None:
            if not self._closing:
                logger.info("WebRTC voice: a botot eltávolították a hangcsatornából (guild %d).", self.guild.id)
                await self._shutdown(change_state=False)
            return

        new_channel = self.guild.get_channel(int(channel_id))
        if new_channel is not None and new_channel.id != self.channel.id:
            self.channel = new_channel  # type: ignore[assignment]
        self._voice_state_event.set()

    async def on_voice_server_update(self, data: VoiceServerUpdatePayload, /) -> None:
        endpoint = data.get("endpoint")
        if endpoint is None:
            logger.warning("WebRTC voice: VOICE_SERVER_UPDATE endpoint nélkül érkezett, várakozás...")
            return

        changed = self.token is not None and (self.token != data["token"] or self.endpoint != endpoint)
        self.token = data["token"]
        self.endpoint = endpoint
        self._voice_server_event.set()

        # Server switched while we were fully connected -> rebuild media connection
        if changed and not self._connect_lock.locked() and not self._closing and self._pc is not None:
            logger.info("WebRTC voice: hangszerver váltás, újracsatlakozás (%s)...", endpoint)
            self._schedule_reconnect()

    async def connect(
        self,
        *,
        timeout: float,
        reconnect: bool,
        self_deaf: bool = False,
        self_mute: bool = False,
    ) -> None:
        self._timeout = timeout
        self._reconnect = reconnect
        self.self_deaf = self_deaf
        self.self_mute = self_mute
        self._closing = False

        try:
            async with self._connect_lock:
                await asyncio.wait_for(self._full_connect(), timeout=timeout)
        except BaseException as exc:
            logger.warning("WebRTC voice csatlakozás sikertelen (guild %d): %r", self.guild.id, exc)
            await self._shutdown(change_state=True)
            raise

    async def disconnect(self, *, force: bool = False) -> None:
        if not force and not self.is_connected():
            return
        await self._shutdown(change_state=True)

    async def move_to(self, channel: discord.abc.Snowflake | None, *, timeout: float | None = 30.0) -> None:
        if channel is None:
            await self.disconnect(force=True)
            return

        target = self.guild.get_channel(channel.id)
        if target is None:
            raise WebRTCVoiceError("A cél hangcsatorna nem található.")

        async with self._connect_lock:
            await self._close_media()
            self.channel = target  # type: ignore[assignment]
            await asyncio.wait_for(self._full_connect(), timeout=timeout or self._timeout)

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        try:
            super().cleanup()
        except Exception:
            logger.debug("VoiceProtocol cleanup hiba", exc_info=True)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        return (
            not self._closing
            and self._ws is not None
            and not self._ws.closed
            and self._pc is not None
            and self._pc.connectionState == "connected"
        )

    @property
    def latency(self) -> float:
        return float("inf")

    @property
    def average_latency(self) -> float:
        return float("inf")

    # ------------------------------------------------------------------
    # Connection flow
    # ------------------------------------------------------------------

    async def _full_connect(self) -> None:
        self._voice_state_event.clear()
        self._voice_server_event.clear()
        logger.info("WebRTC voice: csatlakozás a(z) '%s' csatornához (guild %d)...", self.channel.name, self.guild.id)

        had_token = self.token is not None
        await self.guild.change_voice_state(channel=self.channel, self_deaf=self.self_deaf, self_mute=self.self_mute)
        await self._voice_state_event.wait()
        if had_token:
            # On a channel move the server may keep the existing voice token/endpoint
            try:
                await asyncio.wait_for(self._voice_server_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                logger.info("WebRTC voice: nem jött új VOICE_SERVER_UPDATE, a korábbi tokennel folytatjuk.")
        else:
            await self._voice_server_event.wait()
        await self._open_media()

    async def _open_media(self) -> None:
        if not self.endpoint or not self.token or not self.session_id:
            raise WebRTCVoiceError("Hiányzó hangszerver adatok (endpoint/token/session).")

        url = build_voice_ws_url(self.endpoint)
        logger.info("WebRTC voice: voice gateway kapcsolódás: %s", url)
        self._ws = await self.client.http.ws_connect(url)

        hello = await self._wait_for_op(OP_HELLO)
        self._heartbeat_interval = max(1.0, float(hello.get("heartbeat_interval", 30000)) / 1000.0)
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name=f"webrtc-voice-heartbeat-{self.guild.id}")

        await self._send(
            OP_IDENTIFY,
            {
                "server_id": str(self.guild.id),
                "user_id": str(self.user.id),
                "session_id": self.session_id,
                "token": self.token,
                "video": False,
                "max_dave_protocol_version": MAX_DAVE_PROTOCOL_VERSION,
            },
        )
        ready = await self._wait_for_op(OP_READY)
        logger.info(
            "WebRTC voice: READY (media %s:%s, szerver ssrc=%s)",
            ready.get("ip"),
            ready.get("port"),
            ready.get("ssrc"),
        )

        # --- WebRTC offer ---
        self._ice_connected.clear()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self._pc = pc

        @pc.on("connectionstatechange")
        async def _on_state_change() -> None:
            state = pc.connectionState
            logger.info("WebRTC voice: kapcsolat állapota: %s (guild %d)", state, self.guild.id)
            if state == "connected":
                self._ice_connected.set()
            elif state in ("failed", "closed") and pc is self._pc and not self._closing:
                self._ice_connected.clear()
                if state == "failed":
                    self._schedule_reconnect()

        self._track = _BotAudioTrack(self)
        self._transceiver = pc.addTransceiver(self._track, direction="sendonly")

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        local_description = pc.localDescription
        if local_description is None:
            raise WebRTCVoiceError("Nem sikerült létrehozni a helyi WebRTC ajánlatot.")
        local_sdp = local_description.sdp
        local_info = _local_offer_info(local_sdp)
        partial_offer = _build_partial_offer(local_info)

        await self._send(
            OP_SELECT_PROTOCOL,
            {
                "protocol": "webrtc",
                "data": partial_offer,
                "sdp": partial_offer,
                "codecs": [
                    {
                        "name": "opus",
                        "type": "audio",
                        "priority": 1000,
                        "payload_type": local_info["opus_pt"],
                    }
                ],
                "rtc_connection_id": str(uuid.uuid4()),
            },
        )
        session = await self._wait_for_op(OP_SESSION_DESCRIPTION)
        await self._on_session_description(session)
        remote_info = _parse_partial_answer(str(session.get("sdp", "")))
        logger.info("WebRTC voice: SESSION_DESCRIPTION megérkezett (media %s:%d)", remote_info["ip"], remote_info["port"])

        answer = _build_full_answer(remote_info, local_info)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer, type="answer"))

        # Start the background reader before waiting for ICE so heartbeats ACKs etc. are consumed
        self._ws_task = asyncio.create_task(self._ws_reader(self._ws), name=f"webrtc-voice-ws-{self.guild.id}")

        await self._ice_connected.wait()

        self.ssrc = self._transceiver.sender._ssrc  # aiortc generates the SSRC of our outgoing stream
        await self._send(OP_VIDEO, {"audio_ssrc": self.ssrc, "video_ssrc": 0, "rtx_ssrc": 0, "streams": []})
        self._speaking = False
        if self._playback is not None and not self._playback.finished:
            await self._set_speaking(True)

        logger.info("WebRTC voice: hangkapcsolat kész (guild %d, ssrc=%d).", self.guild.id, self.ssrc)

    async def _wait_for_op(self, op: int) -> dict[str, Any]:
        """Read messages until the requested opcode arrives (used only during the handshake)."""
        ws = self._ws
        if ws is None:
            raise WebRTCVoiceError("A voice websocket nincs megnyitva.")
        while True:
            msg = await ws.receive()
            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                raise WebRTCVoiceError(f"A hangszerver lezárta a kapcsolatot (kód: {ws.close_code}, ok: {msg.extra}).")
            if msg.type == aiohttp.WSMsgType.ERROR:
                raise WebRTCVoiceError(f"Voice websocket hiba: {ws.exception()}")
            if msg.type == aiohttp.WSMsgType.BINARY:
                await self._handle_binary(msg.data)
                continue
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            payload = json.loads(msg.data)
            if payload.get("op") == op:
                data = payload.get("d")
                return data if isinstance(data, dict) else {}
            await self._handle_event(payload)

    async def _ws_reader(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        await self._handle_event(json.loads(msg.data))
                    except Exception:
                        logger.warning("Voice WS üzenet feldolgozási hiba", exc_info=True)
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    try:
                        await self._handle_binary(msg.data)
                    except Exception:
                        logger.warning("Voice WS bináris (DAVE) üzenet feldolgozási hiba", exc_info=True)
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Voice WS olvasási hiba", exc_info=True)

        if ws is self._ws and not self._closing:
            logger.warning("WebRTC voice: a voice websocket lezárult (kód: %s), újracsatlakozás...", ws.close_code)
            self._schedule_reconnect()

    async def _handle_event(self, payload: dict[str, Any]) -> None:
        op = payload.get("op")
        data = payload.get("d")
        if op == OP_HEARTBEAT_ACK:
            return
        if op == OP_CLIENT_DISCONNECT:
            logger.debug("Voice: kliens lecsatlakozott: %s", data)
            return
        if not isinstance(data, dict):
            data = {}
        if op == OP_SESSION_DESCRIPTION:
            await self._on_session_description(data)
            return
        if op == OP_DAVE_PREPARE_EPOCH:
            logger.debug("DAVE: prepare epoch %s (v%s)", data.get("epoch"), data.get("protocol_version"))
            if int(data.get("epoch", 0)) == 1:
                self.dave_protocol_version = int(data.get("protocol_version", 0))
                await self._reinit_dave_session()
            return
        if self.dave_session is None:
            logger.debug("Voice WS esemény op=%s", op)
            return
        if op == OP_DAVE_PREPARE_TRANSITION:
            transition_id = int(data.get("transition_id", 0))
            version = int(data.get("protocol_version", 0))
            logger.debug("DAVE: prepare transition %d -> v%d", transition_id, version)
            self._dave_pending_transitions[transition_id] = version
            if transition_id == 0:
                self._execute_dave_transition(transition_id)
            else:
                if version == 0:
                    self.dave_session.set_passthrough_mode(True, 120)
                await self._send(OP_DAVE_TRANSITION_READY, {"transition_id": transition_id})
        elif op == OP_DAVE_EXECUTE_TRANSITION:
            self._execute_dave_transition(int(data.get("transition_id", 0)))
        else:
            logger.debug("Voice WS esemény op=%s", op)

    # ------------------------------------------------------------------
    # DAVE (E2EE voice)
    # ------------------------------------------------------------------

    async def _on_session_description(self, data: dict[str, Any]) -> None:
        version = int(data.get("dave_protocol_version") or 0)
        self.dave_protocol_version = version
        logger.info("WebRTC voice: DAVE protokoll verzió: %d (guild %d)", version, self.guild.id)
        if version > 0:
            await self._reinit_dave_session()

    async def _send_binary(self, op: int, data: bytes) -> None:
        if self._ws is None or self._ws.closed:
            raise WebRTCVoiceError("A voice websocket le van zárva.")
        await self._ws.send_bytes(bytes([op]) + bytes(data))

    async def _reinit_dave_session(self) -> None:
        if self.dave_protocol_version > 0:
            if not HAS_DAVE:
                raise WebRTCVoiceError("A hangcsatorna DAVE titkosítást kér, de a 'davey' csomag nincs telepítve (pip install davey).")
            if self.dave_session is not None:
                self.dave_session.reinit(self.dave_protocol_version, self.user.id, self.channel.id)
            else:
                self.dave_session = davey.DaveSession(self.dave_protocol_version, self.user.id, self.channel.id)
            await self._send_binary(OP_MLS_KEY_PACKAGE, self.dave_session.get_serialized_key_package())
        elif self.dave_session is not None:
            self.dave_session.reset()
            self.dave_session.set_passthrough_mode(True, 10)

    async def _recover_from_invalid_commit(self, transition_id: int) -> None:
        await self._send(OP_MLS_INVALID_COMMIT_WELCOME, {"transition_id": transition_id})
        await self._reinit_dave_session()

    def _execute_dave_transition(self, transition_id: int) -> None:
        if transition_id not in self._dave_pending_transitions:
            logger.debug("DAVE: ismeretlen transition id %d", transition_id)
            return
        old_version = self.dave_protocol_version
        self.dave_protocol_version = self._dave_pending_transitions.pop(transition_id)
        if old_version != self.dave_protocol_version and self.dave_protocol_version == 0:
            self._dave_downgraded = True
        elif transition_id > 0 and self._dave_downgraded:
            self._dave_downgraded = False
            if self.dave_session is not None:
                self.dave_session.set_passthrough_mode(True, 10)
        logger.debug("DAVE: transition %d végrehajtva (v%d)", transition_id, self.dave_protocol_version)

    async def _handle_binary(self, msg: bytes) -> None:
        if len(msg) < 3:
            return
        op = msg[2]
        session = self.dave_session
        if session is None:
            return
        if op == OP_MLS_EXTERNAL_SENDER:
            session.set_external_sender(msg[3:])
        elif op == OP_MLS_PROPOSALS:
            optype = msg[3]
            result = session.process_proposals(
                davey.ProposalsOperationType.append if optype == 0 else davey.ProposalsOperationType.revoke,
                msg[4:],
            )
            if isinstance(result, davey.CommitWelcome):
                payload = result.commit + result.welcome if result.welcome else result.commit
                await self._send_binary(OP_MLS_COMMIT_WELCOME, payload)
        elif op in (OP_MLS_ANNOUNCE_COMMIT_TRANSITION, OP_MLS_WELCOME):
            transition_id = struct.unpack_from(">H", msg, 3)[0]
            try:
                if op == OP_MLS_WELCOME:
                    session.process_welcome(msg[5:])
                else:
                    session.process_commit(msg[5:])
                if transition_id != 0:
                    self._dave_pending_transitions[transition_id] = self.dave_protocol_version
                    await self._send(OP_DAVE_TRANSITION_READY, {"transition_id": transition_id})
            except Exception:
                logger.warning("DAVE: érvénytelen commit/welcome (transition %d), újrakezdés", transition_id, exc_info=True)
                await self._recover_from_invalid_commit(transition_id)

    @property
    def can_encrypt(self) -> bool:
        session = self.dave_session
        return self.dave_protocol_version != 0 and session is not None and session.ready

    def _encrypt_opus(self, data: bytes) -> bytes:
        if not self.can_encrypt:
            return data
        try:
            return self.dave_session.encrypt_opus(data)
        except Exception:
            logger.debug("DAVE titkosítási hiba", exc_info=True)
            return data

    async def _heartbeat_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._heartbeat_interval * 0.75)
                # Spacebar requires a numeric nonce (it closes with Decode_error on objects)
                await self._send(OP_HEARTBEAT, int(time.time() * 1000))
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug("Voice heartbeat hiba", exc_info=True)

    async def _send(self, op: int, data: Any) -> None:
        if self._ws is None or self._ws.closed:
            raise WebRTCVoiceError("A voice websocket le van zárva.")
        await self._ws.send_str(json.dumps({"op": op, "d": data}))

    async def _set_speaking(self, speaking: bool) -> None:
        if self._speaking == speaking or self.ssrc is None:
            return
        self._speaking = speaking
        try:
            await self._send(OP_SPEAKING, {"speaking": 1 if speaking else 0, "delay": 0, "ssrc": self.ssrc})
        except Exception:
            logger.debug("SPEAKING küldése sikertelen", exc_info=True)

    def _schedule_reconnect(self) -> None:
        if self._closing or not self._reconnect:
            return
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return
        self._reconnect_task = asyncio.create_task(self._reconnect_loop(), name=f"webrtc-voice-reconnect-{self.guild.id}")

    async def _reconnect_loop(self) -> None:
        for attempt in range(1, 4):
            if self._closing:
                return
            await asyncio.sleep(attempt * 2)
            try:
                async with self._connect_lock:
                    await self._close_media()
                    await asyncio.wait_for(self._open_media(), timeout=self._timeout)
                logger.info("WebRTC voice: sikeres újracsatlakozás (%d. próbálkozás).", attempt)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("WebRTC voice: újracsatlakozás sikertelen (%d/3): %r", attempt, exc)
        logger.error("WebRTC voice: nem sikerült újracsatlakozni, kilépés a hangcsatornából (guild %d).", self.guild.id)
        await self._shutdown(change_state=True)

    async def _close_media(self) -> None:
        """Tear down websocket + peer connection, keeping the playback session alive."""
        current = asyncio.current_task()
        for task in (self._heartbeat_task, self._ws_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        self._heartbeat_task = None
        self._ws_task = None

        ws, self._ws = self._ws, None
        if ws is not None and not ws.closed:
            try:
                await ws.close()
            except Exception:
                pass

        pc, self._pc = self._pc, None
        self._ice_connected.clear()
        if self._track is not None:
            self._track.stop()
            self._track = None
        self._transceiver = None
        self.dave_session = None
        self.dave_protocol_version = 0
        self._dave_pending_transitions.clear()
        self._dave_downgraded = False
        if pc is not None:
            try:
                await pc.close()
            except Exception:
                logger.debug("PeerConnection lezárási hiba", exc_info=True)
        self._speaking = False

    async def _shutdown(self, *, change_state: bool) -> None:
        if self._closing and self._cleaned_up:
            return
        self._closing = True

        if self._playback is not None:
            self._playback.stop()
            self._playback = None

        if self._reconnect_task is not None and self._reconnect_task is not asyncio.current_task():
            self._reconnect_task.cancel()
        self._reconnect_task = None

        await self._close_media()

        if change_state:
            try:
                await self.guild.change_voice_state(channel=None)
            except Exception:
                logger.debug("Voice state törlési hiba", exc_info=True)

        self.cleanup()

    # ------------------------------------------------------------------
    # Playback API (mirrors discord.VoiceClient)
    # ------------------------------------------------------------------

    def _next_pcm_frame(self) -> bytes:
        playback = self._playback
        if playback is None:
            return SILENCE
        data = playback.next_frame()
        if playback.finished and self._speaking:
            self._spawn(self._set_speaking(False))
        return data

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Schedule a coroutine on the bot loop from any thread (VoiceClient methods are thread-safe)."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.loop.create_task(coro)
        else:
            asyncio.run_coroutine_threadsafe(coro, self.loop)

    def play(
        self,
        source: discord.AudioSource,
        *,
        after: Callable[[Exception | None], Any] | None = None,
        **_: Any,
    ) -> None:
        if not self.is_connected():
            raise discord.ClientException("Not connected to voice.")
        if not isinstance(source, discord.AudioSource):
            raise TypeError(f"source must be an AudioSource not {source.__class__.__name__}")
        if source.is_opus():
            raise discord.ClientException("A WebRTC hangkliens csak PCM forrásokat támogat.")
        if self.is_playing() or self.is_paused():
            raise discord.ClientException("Already playing audio.")

        session = _PlaybackSession(source, after, self.loop)
        self._playback = session
        session.start()
        self._spawn(self._set_speaking(True))

    def is_playing(self) -> bool:
        playback = self._playback
        return playback is not None and not playback.finished and not playback.paused

    def is_paused(self) -> bool:
        playback = self._playback
        return playback is not None and not playback.finished and playback.paused

    def pause(self) -> None:
        if self._playback is not None and not self._playback.finished:
            self._playback.paused = True
            self._spawn(self._set_speaking(False))

    def resume(self) -> None:
        if self._playback is not None and not self._playback.finished:
            self._playback.paused = False
            self._spawn(self._set_speaking(True))

    def stop(self) -> None:
        playback, self._playback = self._playback, None
        if playback is not None:
            playback.stop()
        self._spawn(self._set_speaking(False))

    @property
    def source(self) -> discord.AudioSource | None:
        return self._playback.source if self._playback else None
