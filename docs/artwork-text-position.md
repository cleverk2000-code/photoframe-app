# GPT artwork text positioning (HA add-on 0.1.20+)

Settings → 명화 표시 → GPT 추천으로 제목·해설 위치 자동 조정 is on by default. Turning it off restores top-right title and bottom-right caption; it does not change the crop, schedule or Kidsnote.

For each artwork in the authenticated `api/curated-stage` payload, curate two positions independently after inspecting the public museum image and how it covers the 800×480 frame:

- `title_side`: `left` or `right`, always at the top.
- `caption_side`: `left` or `right`, always at the bottom.
- `protected_boxes`: up to eight narrowly bounded faces/important subjects, as `[left, top, right, bottom]` rectangles in normalized **original image** coordinates. This is separate from the optional `subject_box` that centers the crop.

Prefer right when both sides are clear; otherwise use the side with less overlap. The renderer projects each rectangle through the actual crop and checks it against measured text bounds; if both are safe, it selects the right even if a different recommendation was supplied. If both overlap equally, the GPT choice breaks the tie. Without rectangles, the renderer accepts the GPT recommendation and otherwise keeps the legacy right placement (with a reviewed exception for the previously scheduled Renoir artwork, ID 14655).

Omit the three fields when targeting an older deployed add-on. This feature does not make any new external model calls on the HA server. The curator supplies the metadata through the existing workflow.
