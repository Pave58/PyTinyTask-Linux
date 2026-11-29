use std::slice;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct PathSegment {
    x1: f64,
    y1: f64,
    x2: f64,
    y2: f64,
    rgba: u32,
    width: u32,
    dashed: u8,
    _reserved: [u8; 3],
}

#[repr(C)]
pub struct CursorAction {
    timestamp: f64,
    kind: u8,
    has_position: u8,
    _reserved: [u8; 6],
    x: i64,
    y: i64,
    dx: i64,
    dy: i64,
}

fn clip_line(
    x1: f64,
    y1: f64,
    x2: f64,
    y2: f64,
    width: u32,
    height: u32,
) -> Option<(f64, f64, f64, f64, f64, f64)> {
    if width == 0 || height == 0 {
        return None;
    }

    let dx = x2 - x1;
    let dy = y2 - y1;
    let xmax = (width - 1) as f64;
    let ymax = (height - 1) as f64;
    let p = [-dx, dx, -dy, dy];
    let q = [x1, xmax - x1, y1, ymax - y1];
    let mut t0: f64 = 0.0;
    let mut t1: f64 = 1.0;

    for i in 0..4 {
        if p[i] == 0.0 {
            if q[i] < 0.0 {
                return None;
            }
            continue;
        }
        let ratio = q[i] / p[i];
        if p[i] < 0.0 {
            if ratio > t1 {
                return None;
            }
            t0 = t0.max(ratio);
        } else {
            if ratio < t0 {
                return None;
            }
            t1 = t1.min(ratio);
        }
    }

    if t1 < t0 {
        return None;
    }
    Some((
        x1 + t0 * dx,
        y1 + t0 * dy,
        x1 + t1 * dx,
        y1 + t1 * dy,
        t0,
        t1,
    ))
}

fn put_pixel(pixels: &mut [u8], width: u32, height: u32, x: i32, y: i32, rgba: u32) {
    if x < 0 || y < 0 || x >= width as i32 || y >= height as i32 {
        return;
    }
    let offset = ((y as usize * width as usize) + x as usize) * 4;
    pixels[offset] = (rgba & 0xff) as u8;
    pixels[offset + 1] = ((rgba >> 8) & 0xff) as u8;
    pixels[offset + 2] = ((rgba >> 16) & 0xff) as u8;
    pixels[offset + 3] = ((rgba >> 24) & 0xff) as u8;
}

fn draw_solid_line(
    pixels: &mut [u8],
    width: u32,
    height: u32,
    x1: f64,
    y1: f64,
    x2: f64,
    y2: f64,
    rgba: u32,
    thickness: u32,
) {
    let Some((cx1, cy1, cx2, cy2, _, _)) = clip_line(x1, y1, x2, y2, width, height) else {
        return;
    };

    let mut x = cx1.round() as i32;
    let mut y = cy1.round() as i32;
    let end_x = cx2.round() as i32;
    let end_y = cy2.round() as i32;
    let dx = (end_x - x).abs();
    let sx = if x < end_x { 1 } else { -1 };
    let dy = -(end_y - y).abs();
    let sy = if y < end_y { 1 } else { -1 };
    let mut error = dx + dy;
    let brush = thickness.max(1).min(32) as i32;
    let low = -(brush / 2);
    let high = low + brush - 1;

    loop {
        for oy in low..=high {
            for ox in low..=high {
                put_pixel(pixels, width, height, x + ox, y + oy, rgba);
            }
        }
        if x == end_x && y == end_y {
            break;
        }
        let doubled = 2 * error;
        if doubled >= dy {
            error += dy;
            x += sx;
        }
        if doubled <= dx {
            error += dx;
            y += sy;
        }
    }
}

fn draw_dashed_line(pixels: &mut [u8], width: u32, height: u32, segment: &PathSegment) {
    let Some((_, _, _, _, t0, t1)) = clip_line(
        segment.x1, segment.y1, segment.x2, segment.y2, width, height,
    ) else {
        return;
    };
    let dx = segment.x2 - segment.x1;
    let dy = segment.y2 - segment.y1;
    let length = dx.hypot(dy);
    if !length.is_finite() || length <= f64::EPSILON {
        return;
    }

    const DASH_ON: f64 = 5.0;
    const DASH_OFF: f64 = 4.0;
    const DASH_PERIOD: f64 = DASH_ON + DASH_OFF;
    let first = (t0 * length / DASH_PERIOD).floor() * DASH_PERIOD;
    let last = (t1 * length).min(length);
    let mut distance = first;
    let mut drawn = 0usize;

    while distance < last && drawn < 1_000_000 {
        let dash_start = distance.max(t0 * length);
        let dash_end = (distance + DASH_ON).min(last);
        if dash_end > dash_start {
            let start_t = dash_start / length;
            let end_t = dash_end / length;
            draw_solid_line(
                pixels,
                width,
                height,
                segment.x1 + dx * start_t,
                segment.y1 + dy * start_t,
                segment.x1 + dx * end_t,
                segment.y1 + dy * end_t,
                segment.rgba,
                segment.width,
            );
        }
        distance += DASH_PERIOD;
        drawn += 1;
    }
}

/// Render the path segments into a caller-owned, transparent RGBA buffer.
///
/// `rgba` is packed little-endian by byte: red in bits 0..7, then green, blue,
/// and alpha. Returns 0 on success and a negative value for invalid input.
#[no_mangle]
pub unsafe extern "C" fn pytinytask_render_paths(
    width: u32,
    height: u32,
    segments: *const PathSegment,
    count: usize,
    output: *mut u8,
) -> i32 {
    if width == 0 || height == 0 || output.is_null() || (count > 0 && segments.is_null()) {
        return -1;
    }
    let Some(byte_count) = (width as usize)
        .checked_mul(height as usize)
        .and_then(|size| size.checked_mul(4))
    else {
        return -2;
    };

    let pixels = slice::from_raw_parts_mut(output, byte_count);
    pixels.fill(0);
    if count == 0 {
        return 0;
    }
    let path = slice::from_raw_parts(segments, count);

    for segment in path {
        if !segment.x1.is_finite()
            || !segment.y1.is_finite()
            || !segment.x2.is_finite()
            || !segment.y2.is_finite()
        {
            continue;
        }
        if segment.dashed != 0 {
            draw_dashed_line(pixels, width, height, segment);
        } else {
            draw_solid_line(
                pixels,
                width,
                height,
                segment.x1,
                segment.y1,
                segment.x2,
                segment.y2,
                segment.rgba,
                segment.width,
            );
        }
    }

    0
}

/// Build one cursor position for every action. The output uses i64::MIN for
/// actions before the first known cursor position. Python can then binary
/// search the timestamps without scanning the whole macro during preview.
#[no_mangle]
pub unsafe extern "C" fn pytinytask_build_cursor_index(
    actions: *const CursorAction,
    count: usize,
    output: *mut i64,
) -> i32 {
    if output.is_null() || (count > 0 && actions.is_null()) {
        return -1;
    }
    // from_raw_parts requires a non-null pointer even for a zero length.
    if count == 0 {
        return 0;
    }
    let source = slice::from_raw_parts(actions, count);
    let positions = slice::from_raw_parts_mut(output, count.saturating_mul(2));
    let mut cursor_x: Option<i64> = None;
    let mut cursor_y: Option<i64> = None;

    for (index, action) in source.iter().enumerate() {
        match action.kind {
            1 => {
                // mouse_delta
                if cursor_x.is_none() || cursor_y.is_none() {
                    if action.has_position != 0 {
                        cursor_x = Some(action.x);
                        cursor_y = Some(action.y);
                    }
                }
                if let (Some(x), Some(y)) = (cursor_x, cursor_y) {
                    cursor_x = Some(x.saturating_add(action.dx));
                    cursor_y = Some(y.saturating_add(action.dy));
                }
            }
            2 | 3 | 4 | 5 => {
                // move, click, release, scroll
                if action.has_position != 0 {
                    cursor_x = Some(action.x);
                    cursor_y = Some(action.y);
                }
            }
            _ => {}
        }

        let offset = index * 2;
        positions[offset] = cursor_x.unwrap_or(i64::MIN);
        positions[offset + 1] = cursor_y.unwrap_or(i64::MIN);
    }

    0
}
