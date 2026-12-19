@echo off
setlocal
if not exist "%LOCALAPPDATA%\CS2Radar\Review" mkdir "%LOCALAPPDATA%\CS2Radar\Review"
pushd "%LOCALAPPDATA%\CS2Radar\Review" || exit /b 1
if defined CS2RADAR_REVIEW_MODEL (
  call opencode mini -m "%CS2RADAR_REVIEW_MODEL%"
) else (
  echo Choose DeepSeek 1214 in OpenCode before pasting the review.
  call opencode mini
)
popd
