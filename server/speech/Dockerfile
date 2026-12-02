# speaches, plus one fix: Kokoro's float audio is converted to int16 without clamping, so peaks
# above full scale wrap to the opposite sign (audible crackles). Clamp first.
FROM ghcr.io/speaches-ai/speaches@sha256:21e3df06d842fb7802ab470dd77c25f0e8c0d22950e8d8c6ae886e851af53ef8
RUN f=/home/ubuntu/speaches/src/speaches/executors/kokoro/utils.py \
 && grep -q 'normalized_audio_data = (audio_data \* np.iinfo(np.int16).max).astype(np.int16)' $f \
 && sed -i 's/normalized_audio_data = (audio_data \* np.iinfo(np.int16).max)/normalized_audio_data = (np.clip(audio_data, -1.0, 1.0) * np.iinfo(np.int16).max)/' $f \
 && grep -q 'np.clip(audio_data, -1.0, 1.0)' $f
