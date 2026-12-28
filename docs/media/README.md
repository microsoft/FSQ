# Public demonstration media

The current promotional demonstration is **FSQ v0.5.5 Android Strict Replay** (`examples/android/cross-app-receipt-to-expense.fsq.yaml`): deterministic bidirectional cross-app replay between Markor and Pro Expense (26/26 steps passed, 5 explicit assertions, 0 LLM calls) with an offline `fsq.report/v1` HTML evidence report.

- [Published MP4 video (0:42, 1920×1080, 1.1 MB)](https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4) (`frontend/website/public/media/v0.5.5-android-strict-replay-demo.mp4`, published on GitHub Pages and excluded from Python sdist)
- `v0.5.5-android-demo-poster.png`: 1920×1080 poster frame extracted from the v0.5.5 demonstration.
- `v0.5.5-android-strict-replay-demo.en.srt`: English captions (9 cues).
- `v0.5.5-android-strict-replay-demo.en.vtt`: the same 9 cues converted to WebVTT for the native browser player.
- [Source identities and run provenance](v0.5.5-android-demo-provenance.md)
- [Observed acceptance and pending verification](media-acceptance.md)

The READMEs embed the GitHub `user-attachments` inline MP4 player (`https://github.com/user-attachments/assets/faf40460-e6a7-42d4-b7e3-f3240263ee25`) with Website MP4, caption, and provenance links; the Website and [standalone demo](../demo.html) activate native playback only on a click and retain explicit MP4, caption, and provenance links. The Website serves the compact MP4, poster, screenshots, and WebVTT captions directly from the GitHub Pages origin.

The share image `../assets/social-preview.png` uses the same white/green identity and the headline “Describe a goal. Test the real app.”. Its byte-identical Website publication copy is `frontend/website/public/social-preview.png`; the stable social metadata URL is `https://microsoft.github.io/FSQ/social-preview.png`.

## Historical assets

The prior FSQ `0.2.1` Android Quick Test assets (`quick-test-poster.png`, `quick-test-task.png`, `quick-test-execution.png`, `quick-test-result.png`, `quick-test.en.srt`, `quick-test.en.vtt`, [quick-test-demo-provenance.md](quick-test-demo-provenance.md), [demo-storyboard.md](demo-storyboard.md)), the versioned thumbnail and Android GIF, `fsq-control-plane-demo.gif`, its [provenance](fsq-control-plane-demo-provenance.md), numbered screenshots `01-describe-goal.png` through `05-inspect-run.png`, and `demo.en.srt` / `demo.zh-CN.srt` remain historical evidence for existing release references. They are not the current promotional demonstration. Retaining them does not validate them against current runtime behavior.
