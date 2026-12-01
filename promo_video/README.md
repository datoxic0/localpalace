# LocalPalace promo video

## Deliverable

- `final.mp4` is the approved 105-second master: 1920×1080, 30 fps, H.264 video, AAC stereo at 48 kHz.
- `draft15_v2/draft.mp4` is the half-size review draft approved before the master render.
- `storyboard.md` contains the six-scene plan and timings; `narration.md` contains the spoken copy.
- `index.html` is the deterministic, offline animation source. `director_brief.json` records its six shots.

## Audio

Narration was synthesized offline using the installed Windows `Microsoft Zira Desktop | en-US` system voice. The score and UI cues are generated locally by the page's Web Audio renderer. The VO is aligned scene-by-scene, with the score ducked underneath it. No paid API, service, or media asset was used. `voiceover/` retains the script, synthesis script, chunks, assembled narration, and final PCM mix for review.

## Rebuild notes

The final image sequence was rendered in short deterministic Edge CDP segments and assembled with FFmpeg because the capture session could not safely hold the entire 3,150-frame render at once. For a fresh render, use the Motion Graphics Forge scripts `render.mjs`, `lint_slop.mjs`, and `validate_brief.mjs` with this page and brief. Recreate the final mix from `final_audio_v2/audio.wav` and `voiceover/voice.wav` using the filter chain documented by `voiceover/mix_voice.txt` (the graph is only for assembling narration; final score/VO balance is encoded in the delivery master workflow).

## Verified product demo

The terminal scene uses the captured output in `demo_output.txt`, produced by running the no-LLM chat and FTS search commands against an isolated database. The schematic UI in the product scene is illustrative; it is not presented as a live app capture.

A separate boosted voice-only WAV is available at `voiceover/voiceover_final.wav`; it includes the scene pauses on the 105-second timeline. The delivery mix places this narration forward of the score.
