import asyncio
import sys
import os
sys.path.insert(0, os.path.abspath("."))
import time
from config import Config
from bot.music.spotify import SpotifyClient
from bot.music.youtube import YouTubeService
from bot.music.models import TrackSource
from bot.music.audio import YTDLPAudioSource
import discord

async def test_isolation_pipeline():
    print("=" * 60)
    print("ISOLATION AUDIO PIPELINE TEST")
    print("=" * 60)
    
    sc = SpotifyClient(Config.SPOTIFY_CLIENT_ID, Config.SPOTIFY_CLIENT_SECRET)
    yt = YouTubeService()
    
    # 1. Spotify track resolution: "Kattos, igor - doopla"
    print("\n[STEP 1] Spotify metadata resolution...")
    track = await sc.get_track("6rtdT0Ka7xpnyYQ3kYy5Dl", 123)
    print(f"Spotify metadata: title='{track.title}', author='{track.author}', duration_ms={track.duration_ms}, isrc={track.isrc}")
    print(f"Artwork: {track.artwork}")
    
    # 2. YouTube mirror matching
    print("\n[STEP 2] YouTube mirror matching...")
    mirror = await yt.find_spotify_mirror(track)
    assert mirror is not None, "Mirror matching failed!"
    print(f"Selected YouTube mirror title: '{mirror.title}'")
    print(f"Selected YouTube webpage_url: '{mirror.webpage_url}'")
    print(f"Selected YouTube video ID / playback input: '{mirror.playback_url}'")
    
    # 3. Audio pipeline startup & validation
    print("\n[STEP 3] YTDLPAudioSource startup & validation...")
    source = YTDLPAudioSource(mirror, yt)
    is_healthy = source.start_and_validate()
    print(f"Pipeline is_healthy: {is_healthy}")
    assert is_healthy, "Pipeline startup failed!"
    
    # 4. Wrap with PCMVolumeTransformer
    print("\n[STEP 4] PCMVolumeTransformer wrapping (volume=0.75)...")
    transformer = discord.PCMVolumeTransformer(source, volume=0.75)
    print(f"Transformer is_opus: {transformer.is_opus()}")
    print(f"Transformer volume: {transformer.volume}")
    
    # 5. Read 5 seconds of audio (250 frames @ 20ms each)
    print("\n[STEP 5] Streaming 5 seconds of PCM frames (250 frames)...")
    total_bytes = 0
    non_zero_frames = 0
    t0 = time.time()
    
    for i in range(250):
        frame = transformer.read()
        total_bytes += len(frame)
        if any(frame):
            non_zero_frames += 1
        if len(frame) < 3840:
            print(f"Premature EOF/partial at frame #{i+1}: {len(frame)} bytes")
            break
            
    elapsed = time.time() - t0
    print(f"\n[RESULTS]")
    print(f"PCM_TOTAL_BYTES: {total_bytes} (expected ~960,000 for 5s)")
    print(f"PCM_NONZERO_FRAMES: {non_zero_frames} / 250")
    print(f"PCM_NONZERO: {non_zero_frames > 0}")
    print(f"Elapsed real time: {elapsed:.2f}s")
    
    # 6. Cleanup & process exit codes
    source.cleanup()
    time.sleep(0.5)
    print(f"yt-dlp exit code: {source.ytdlp_proc.poll()}")
    print(f"FFmpeg exit code: {source.ffmpeg_proc.poll()}")
    
    await sc.close()
    print("\n" + "=" * 60)
    print("ALL ISOLATION TEST ASSERTIONS PASSED!")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(test_isolation_pipeline())
