//! Pixel-exact colour selection, fill, recolour, erase, outline, mask and blend ops.
//! Algorithms match PhotoCraft 0.25.0 (MIT) and Silven's photo_algorithms contracts.

pub const METRIC_LARGEST_CHANNEL: i32 = 0;
pub const METRIC_SPREAD: i32 = 1;
pub const METRIC_HALVED_PAIRS: i32 = 2;

pub const RULE_WAND: i32 = 0;
pub const RULE_BUCKET_VISIBLE: i32 = 1;
pub const RULE_BUCKET_BAND: i32 = 2;

pub const BOUND_AT_MOST: i32 = 0;
pub const BOUND_BELOW: i32 = 1;

const FRINGE_LEVELS: i32 = 216;

#[inline]
pub fn wand_max_diff(tolerance: f64, bound: i32) -> i32 {
    if bound == BOUND_BELOW {
        if tolerance.is_nan() || tolerance <= 1.0 {
            return 0;
        }
        if tolerance >= 256.0 {
            return 255;
        }
        return (tolerance.ceil() as i32) - 1;
    }
    if tolerance.is_nan() || tolerance <= 0.0 {
        return 0;
    }
    ((tolerance + 1e-3).floor() as i32).clamp(0, 255)
}

#[inline]
fn average_seed_color(
    rgba: &[u8],
    w: usize,
    h: usize,
    stride: usize,
    sx: usize,
    sy: usize,
    sample_size: i32,
) -> [u8; 4] {
    let base = sy * stride + sx * 4;
    let clicked = [rgba[base], rgba[base + 1], rgba[base + 2], rgba[base + 3]];
    if sample_size <= 1 || clicked[3] == 0 {
        return clicked;
    }
    let half = (sample_size / 2) as usize;
    let y0 = sy.saturating_sub(half);
    let y1 = (sy + half + 1).min(h);
    let x0 = sx.saturating_sub(half);
    let x1 = (sx + half + 1).min(w);
    let mut sum = [0i64; 3];
    let mut total_w = 0i64;
    for y in y0..y1 {
        let row = y * stride;
        for x in x0..x1 {
            let p = row + x * 4;
            let a = rgba[p + 3] as i64;
            if a == 0 {
                continue;
            }
            sum[0] += rgba[p] as i64 * a;
            sum[1] += rgba[p + 1] as i64 * a;
            sum[2] += rgba[p + 2] as i64 * a;
            total_w += a;
        }
    }
    if total_w <= 0 {
        return clicked;
    }
    let mut avg = clicked;
    for c in 0..3 {
        let v = (sum[c] as f64 / total_w as f64).round() as i32;
        avg[c] = v.clamp(0, 255) as u8;
    }
    avg
}

#[inline]
fn pixel_distance(px: [u8; 4], key: [u8; 4], metric: i32) -> i32 {
    let dr = px[0] as i32 - key[0] as i32;
    let dg = px[1] as i32 - key[1] as i32;
    let db = px[2] as i32 - key[2] as i32;
    let largest = dr.abs().max(dg.abs()).max(db.abs());
    if metric == METRIC_LARGEST_CHANNEL || key[3] != 255 {
        return largest;
    }
    if metric == METRIC_SPREAD {
        if px[3] != 255 {
            return largest;
        }
        let hi = dr.max(dg).max(db).max(0);
        let lo = dr.min(dg).min(db).min(0);
        return hi - lo;
    }
    // HALVED_PAIRS: div_euclid(2) matches Python `// 2` on signed int16.
    if px[3] != 255 {
        return largest;
    }
    let p01 = (px[0] as i32 - px[1] as i32).div_euclid(2);
    let p12 = (px[1] as i32 - px[2] as i32).div_euclid(2);
    let p20 = (px[2] as i32 - px[0] as i32).div_euclid(2);
    let k01 = (key[0] as i32 - key[1] as i32).div_euclid(2);
    let k12 = (key[1] as i32 - key[2] as i32).div_euclid(2);
    let k20 = (key[2] as i32 - key[0] as i32).div_euclid(2);
    let pairs = (p01 - k01).abs().max((p12 - k12).abs()).max((p20 - k20).abs());
    largest.max(pairs * 2)
}

#[inline]
fn matches_pixel(px: [u8; 4], key: [u8; 4], limit: i32, metric: i32, rule: i32) -> bool {
    let kr = key[0] as i32;
    let kg = key[1] as i32;
    let kb = key[2] as i32;
    let ka = key[3] as i32;
    let r = px[0] as i32;
    let g = px[1] as i32;
    let b = px[2] as i32;
    let a = px[3] as i32;

    if ka == 0 {
        if rule == RULE_WAND {
            if a == 0 {
                return true;
            }
            return a <= limit
                && (r - kr).abs() <= limit
                && (g - kg).abs() <= limit
                && (b - kb).abs() <= limit;
        }
        return a == 0;
    }

    if rule == RULE_BUCKET_VISIBLE {
        if a == 0 {
            return false;
        }
        if limit == 255 {
            return true;
        }
        if (r - kr).abs() > limit || (g - kg).abs() > limit || (b - kb).abs() > limit {
            return false;
        }
    } else if rule == RULE_BUCKET_BAND {
        if a == 0 {
            return false;
        }
        if ka != 255 {
            if r == kr && g == kg && b == kb {
                return true;
            }
            if (r - kr).abs() > limit
                || (g - kg).abs() > limit
                || (b - kb).abs() > limit
                || (a - ka).abs() > limit
            {
                return false;
            }
        } else if (r - kr).abs() > limit
            || (g - kg).abs() > limit
            || (b - kb).abs() > limit
            || (a - ka).abs() > limit
        {
            return false;
        }
    } else if (r - kr).abs() > limit
        || (g - kg).abs() > limit
        || (b - kb).abs() > limit
        || (a - ka).abs() > limit
    {
        return false;
    }

    if limit == 0 || ka != 255 || metric == METRIC_LARGEST_CHANNEL || a != 255 {
        return true;
    }
    if metric == METRIC_SPREAD
        && ((kr == 255 && kg == 255 && kb == 255) || (kr == 0 && kg == 0 && kb == 0))
    {
        return true;
    }
    pixel_distance(px, key, metric) <= limit
}

#[inline]
fn fringe_cov(over: i32, alpha: i32) -> u8 {
    let so = over.max(0);
    let sa = alpha.clamp(0, 255);
    (((FRINGE_LEVELS - so).max(0) * sa + FRINGE_LEVELS / 2) / FRINGE_LEVELS) as u8
}

/// Computes the 0..255 selection/operation mask into a packed w*h Vec<u8>.
/// Returns None if seed is invalid/transparent (when disallowed) or cancelled.
#[allow(clippy::too_many_arguments)]
pub fn compute_color_mask(
    w: usize,
    h: usize,
    rgba: &[u8],
    stride: usize,
    seed_x: i32,
    seed_y: i32,
    tolerance: f64,
    contiguous: bool,
    smooth: bool,
    metric: i32,
    rule: i32,
    bound: i32,
    allow_transparent_seed: bool,
    protect_thin: bool,
    sample_size: i32,
    clip_mask: Option<(&[u8], usize)>,
    stop: &dyn Fn() -> bool,
) -> Option<Vec<u8>> {
    if seed_x < 0 || seed_y < 0 || seed_x as usize >= w || seed_y as usize >= h || stop() {
        return None;
    }
    let sx = seed_x as usize;
    let sy = seed_y as usize;
    if let Some((cm, cs)) = clip_mask {
        if cm[sy * cs + sx] == 0 {
            return None;
        }
    }
    let sbase = sy * stride + sx * 4;
    let clicked = [rgba[sbase], rgba[sbase + 1], rgba[sbase + 2], rgba[sbase + 3]];
    let key = if sample_size > 1 {
        average_seed_color(rgba, w, h, stride, sx, sy, sample_size)
    } else {
        clicked
    };
    let limit = wand_max_diff(tolerance, bound);

    if clicked[3] == 0 {
        if !allow_transparent_seed {
            return None;
        }
    } else if contiguous && sample_size > 1 && pixel_distance(clicked, key, metric) > limit {
        return None;
    }

    let n = w.checked_mul(h)?;
    let mut marks = vec![0u8; n];

    if contiguous {
        // 4-connected scanline flood fill directly testing source pixels.
        let mut visited = vec![0u8; n];
        let mut stack = vec![(sx, sy)];
        let is_eligible = |vis: &[u8], x: usize, y: usize| -> bool {
            let idx = y * w + x;
            if vis[idx] != 0 {
                return false;
            }
            if let Some((cm, cs)) = clip_mask {
                if cm[y * cs + x] == 0 {
                    return false;
                }
            }
            let p = y * stride + x * 4;
            let px = [rgba[p], rgba[p + 1], rgba[p + 2], rgba[p + 3]];
            matches_pixel(px, key, limit, metric, rule)
        };
        let mut steps = 0usize;
        while let Some((x, y)) = stack.pop() {
            if (steps & 4095) == 0 && stop() {
                return None;
            }
            steps += 1;
            if !is_eligible(&visited, x, y) {
                continue;
            }
            let mut left = x;
            while left > 0 && is_eligible(&visited, left - 1, y) {
                left -= 1;
            }
            let mut right = x;
            while right + 1 < w && is_eligible(&visited, right + 1, y) {
                right += 1;
            }
            let mrow = y * w;
            for col in left..=right {
                visited[mrow + col] = 1;
                marks[mrow + col] = 255;
            }
            if y > 0 {
                let ny = y - 1;
                let mut in_run = false;
                for col in left..=right {
                    let ok = is_eligible(&visited, col, ny);
                    if ok && !in_run {
                        stack.push((col, ny));
                    }
                    in_run = ok;
                }
            }
            if y + 1 < h {
                let ny = y + 1;
                let mut in_run = false;
                for col in left..=right {
                    let ok = is_eligible(&visited, col, ny);
                    if ok && !in_run {
                        stack.push((col, ny));
                    }
                    in_run = ok;
                }
            }
        }
    } else {
        for y in 0..h {
            if (y & 63) == 0 && stop() {
                return None;
            }
            let row = y * stride;
            let mrow = y * w;
            let c_row = clip_mask.map(|(cm, cs)| &cm[y * cs..y * cs + w]);
            for x in 0..w {
                if let Some(cr) = c_row {
                    if cr[x] == 0 {
                        continue;
                    }
                }
                let p = row + x * 4;
                let px = [rgba[p], rgba[p + 1], rgba[p + 2], rgba[p + 3]];
                if matches_pixel(px, key, limit, metric, rule) {
                    marks[mrow + x] = 255;
                }
            }
        }
    }

    if stop() {
        return None;
    }

    if !smooth {
        return Some(marks);
    }

    // Only the outer 8-connected ring gets partial coverage (never propagates).
    let base = marks.clone();
    let is_transparent_seed = clicked[3] == 0;
    if is_transparent_seed && rule != RULE_BUCKET_VISIBLE && rule != RULE_BUCKET_BAND {
        return Some(marks);
    }
    let read_px = |x: usize, y: usize| -> [u8; 4] {
        let p = y * stride + x * 4;
        [rgba[p], rgba[p + 1], rgba[p + 2], rgba[p + 3]]
    };

    for y in 0..h {
        if (y & 63) == 0 && stop() {
            return None;
        }
        let y0 = y.saturating_sub(1);
        let y1 = (y + 1).min(h - 1);
        let mrow = y * w;
        for x in 0..w {
            if base[mrow + x] != 0 {
                continue;
            }
            if let Some((cm, cs)) = clip_mask {
                if cm[y * cs + x] == 0 {
                    continue;
                }
            }
            let x0 = x.saturating_sub(1);
            let x1 = (x + 1).min(w - 1);
            let mut touches = false;
            'outer: for ny in y0..=y1 {
                let nr = ny * w;
                for nx in x0..=x1 {
                    if base[nr + nx] != 0 {
                        touches = true;
                        break 'outer;
                    }
                }
            }
            if !touches {
                continue;
            }
            let edge = read_px(x, y);
            if is_transparent_seed {
                marks[mrow + x] = 255 - edge[3];
                continue;
            }
            let over = (pixel_distance(edge, key, metric) - limit).max(0);
            let alpha = edge[3].min(key[3]) as i32;
            let mut cov = fringe_cov(over, alpha);
            if protect_thin && cov != 0 && over > 32 {
                // Preserve isolated 1-pixel strokes between two background samples.
                for (dx, dy) in [(1usize, 0usize), (0usize, 1usize)] {
                    let ax = x.saturating_sub(dx);
                    let ay = y.saturating_sub(dy);
                    let bx = (x + dx).min(w - 1);
                    let by = (y + dy).min(h - 1);
                    let pa = read_px(ax, ay);
                    let pb = read_px(bx, by);
                    if pa[3] == key[3]
                        && pb[3] == key[3]
                        && pixel_distance(pa, key, metric) <= limit
                        && pixel_distance(pb, key, metric) <= limit
                    {
                        cov = 0;
                        break;
                    }
                }
            }
            marks[mrow + x] = cov;
        }
    }

    Some(marks)
}

#[inline]
fn set_lum_clip(tr: f32, tg: f32, tb: f32, lum_dst: f32) -> (f32, f32, f32) {
    let lum_t = 0.30 * tr + 0.59 * tg + 0.11 * tb;
    let d = lum_dst - lum_t;
    let mut r = tr + d;
    let mut g = tg + d;
    let mut b = tb + d;
    let lo = r.min(g).min(b);
    let hi = r.max(g).max(b);
    if lo < 0.0 {
        let denom = (lum_dst - lo).max(1e-6);
        let scale = lum_dst / denom;
        r = lum_dst + (r - lum_dst) * scale;
        g = lum_dst + (g - lum_dst) * scale;
        b = lum_dst + (b - lum_dst) * scale;
    }
    if hi > 1.0 {
        let denom = (hi - lum_dst).max(1e-6);
        let scale = (1.0 - lum_dst) / denom;
        r = lum_dst + (r - lum_dst) * scale;
        g = lum_dst + (g - lum_dst) * scale;
        b = lum_dst + (b - lum_dst) * scale;
    }
    (r.clamp(0.0, 1.0), g.clamp(0.0, 1.0), b.clamp(0.0, 1.0))
}

/// Apply Paint Bucket alpha-over composite in place on straight RGBA8 `target`.
pub fn apply_flood_fill(
    w: usize,
    h: usize,
    target: &mut [u8],
    t_stride: usize,
    mask: &[u8],
    sr: u8,
    sg: u8,
    sb: u8,
    opacity: f32,
    stop: &dyn Fn() -> bool,
) -> bool {
    let op = opacity.clamp(0.0, 1.0);
    if op <= 0.0 {
        return false;
    }
    let scale = op / 255.0;
    let (fr, fg, fb) = (sr as f32, sg as f32, sb as f32);
    for y in 0..h {
        if (y & 63) == 0 && stop() {
            return false;
        }
        let trow = y * t_stride;
        let mrow = y * w;
        for x in 0..w {
            let mv = mask[mrow + x];
            if mv == 0 {
                continue;
            }
            let p = trow + x * 4;
            let a_s = mv as f32 * scale;
            let ab = target[p + 3] as f32 * (1.0 / 255.0);
            let inv_as = 1.0 - a_s;
            let ao = a_s + ab * inv_as;
            if ao > 1e-6 {
                let w_b = (ab * inv_as) / ao;
                let w_s = a_s / ao;
                target[p] = (target[p] as f32 * w_b + fr * w_s).round().clamp(0.0, 255.0) as u8;
                target[p + 1] = (target[p + 1] as f32 * w_b + fg * w_s).round().clamp(0.0, 255.0) as u8;
                target[p + 2] = (target[p + 2] as f32 * w_b + fb * w_s).round().clamp(0.0, 255.0) as u8;
                target[p + 3] = (ao * 255.0).round().clamp(0.0, 255.0) as u8;
            } else {
                target[p] = 0;
                target[p + 1] = 0;
                target[p + 2] = 0;
                target[p + 3] = 0;
            }
        }
    }
    true
}

/// Apply Magic Recolor in place on straight RGBA8 `target`. `flat=true` replaces RGB directly, `flat=false` preserves luminance.
pub fn apply_recolor(
    w: usize,
    h: usize,
    target: &mut [u8],
    t_stride: usize,
    mask: &[u8],
    sr: u8,
    sg: u8,
    sb: u8,
    opacity: f32,
    flat: bool,
    stop: &dyn Fn() -> bool,
) -> bool {
    let op = opacity.clamp(0.0, 1.0);
    if op <= 0.0 {
        return false;
    }
    let scale = op / 255.0;
    let (tr, tg, tb) = (sr as f32 / 255.0, sg as f32 / 255.0, sb as f32 / 255.0);
    for y in 0..h {
        if (y & 63) == 0 && stop() {
            return false;
        }
        let trow = y * t_stride;
        let mrow = y * w;
        for x in 0..w {
            let mv = mask[mrow + x];
            if mv == 0 {
                continue;
            }
            let p = trow + x * 4;
            if target[p + 3] == 0 {
                continue;
            }
            let k = mv as f32 * scale;
            let inv_k = 1.0 - k;
            let r0 = target[p] as f32 * (1.0 / 255.0);
            let g0 = target[p + 1] as f32 * (1.0 / 255.0);
            let b0 = target[p + 2] as f32 * (1.0 / 255.0);
            let (nr, ng, nb) = if flat {
                (tr, tg, tb)
            } else {
                let lum_dst = 0.30 * r0 + 0.59 * g0 + 0.11 * b0;
                set_lum_clip(tr, tg, tb, lum_dst)
            };
            target[p] = ((r0 * inv_k + nr * k) * 255.0).round().clamp(0.0, 255.0) as u8;
            target[p + 1] = ((g0 * inv_k + ng * k) * 255.0).round().clamp(0.0, 255.0) as u8;
            target[p + 2] = ((b0 * inv_k + nb * k) * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }
    true
}

/// Apply Magic Eraser alpha reduction in place on straight RGBA8 `target`.
pub fn apply_erase_mask(
    w: usize,
    h: usize,
    target: &mut [u8],
    t_stride: usize,
    mask: &[u8],
    opacity: f32,
    stop: &dyn Fn() -> bool,
) -> bool {
    let op = opacity.clamp(0.0, 1.0);
    let strength = (op * 255.0).round() as u32;
    if strength == 0 {
        return false;
    }
    for y in 0..h {
        if (y & 63) == 0 && stop() {
            return false;
        }
        let trow = y * t_stride;
        let mrow = y * w;
        for x in 0..w {
            let mv = mask[mrow + x] as u32;
            if mv == 0 {
                continue;
            }
            let eff = if strength < 255 {
                (mv * strength + 127) / 255
            } else {
                mv
            };
            let keep = 255 - eff;
            let p = trow + x * 4 + 3;
            target[p] = ((target[p] as u32 * keep + 127) / 255) as u8;
        }
    }
    true
}

/// Fast 4-connected scanline magic eraser matching magic_erase.py contract.
pub fn magic_erase_rgba(
    w: usize,
    h: usize,
    rgba: &mut [u8],
    stride: usize,
    seed_x: i32,
    seed_y: i32,
    tolerance: i32,
    stop: &dyn Fn() -> bool,
) -> bool {
    if seed_x < 0 || seed_y < 0 || seed_x as usize >= w || seed_y as usize >= h || stop() {
        return false;
    }
    let sx = seed_x as usize;
    let sy = seed_y as usize;
    let limit = tolerance.clamp(0, 255);
    let start = sy * stride + sx * 4;
    let red = rgba[start] as i32;
    let green = rgba[start + 1] as i32;
    let blue = rgba[start + 2] as i32;
    let alpha = rgba[start + 3];
    if alpha == 0 {
        return false;
    }
    let matches = |buf: &[u8], x: usize, y: usize| -> bool {
        let p = y * stride + x * 4;
        buf[p + 3] != 0
            && (buf[p] as i32 - red).abs() <= limit
            && (buf[p + 1] as i32 - green).abs() <= limit
            && (buf[p + 2] as i32 - blue).abs() <= limit
    };

    let mut stack = vec![(sx, sy)];
    let mut steps = 0usize;
    while let Some((x, y)) = stack.pop() {
        if (steps & 4095) == 0 && stop() {
            return false;
        }
        steps += 1;
        if !matches(rgba, x, y) {
            continue;
        }
        let mut left = x;
        while left > 0 && matches(rgba, left - 1, y) {
            left -= 1;
        }
        let mut right = x;
        while right + 1 < w && matches(rgba, right + 1, y) {
            right += 1;
        }
        let row = y * stride;
        rgba[row + left * 4..row + (right + 1) * 4].fill(0);
        if y > 0 {
            let ny = y - 1;
            let mut in_run = false;
            for col in left..=right {
                let ok = matches(rgba, col, ny);
                if ok && !in_run {
                    stack.push((col, ny));
                }
                in_run = ok;
            }
        }
        if y + 1 < h {
            let ny = y + 1;
            let mut in_run = false;
            for col in left..=right {
                let ok = matches(rgba, col, ny);
                if ok && !in_run {
                    stack.push((col, ny));
                }
                in_run = ok;
            }
        }
    }
    true
}

/// Marching-ants selection outline from Gray8 mask (3x3 morphological gradient + 2x2 black halo).
pub fn selection_outline_from_mask(
    w: usize,
    h: usize,
    mask: &[u8],
    mask_stride: usize,
    out_argb: &mut [u32],
    out_stride_px: usize,
) {
    let mut border = vec![0u8; w * h];
    for y in 0..h {
        let y0 = y.saturating_sub(1);
        let y1 = (y + 1).min(h - 1);
        for x in 0..w {
            let x0 = x.saturating_sub(1);
            let x1 = (x + 1).min(w - 1);
            let mut mn = 255u8;
            let mut mx = 0u8;
            for ny in y0..=y1 {
                let r = ny * mask_stride;
                for nx in x0..=x1 {
                    let v = mask[r + nx];
                    mn = mn.min(v);
                    mx = mx.max(v);
                }
            }
            border[y * w + x] = mx - mn;
        }
    }
    // OpenCV dilate with 2x2 kernel anchored at (1, 1) -> looks at (x-1..=x, y-1..=y).
    for y in 0..h {
        let orow = y * out_stride_px;
        let y0 = y.saturating_sub(1);
        for x in 0..w {
            let x0 = x.saturating_sub(1);
            let mut halo = false;
            'check: for ny in y0..=y {
                let br = ny * w;
                for nx in x0..=x {
                    if border[br + nx] != 0 {
                        halo = true;
                        break 'check;
                    }
                }
            }
            let b = border[y * w + x];
            if b != 0 {
                out_argb[orow + x] = if ((x + y) & 7) < 4 { 0xFFFF_FFFF } else { 0xFF00_0000 };
            } else if halo {
                out_argb[orow + x] = 0xFF00_0000;
            } else {
                out_argb[orow + x] = 0;
            }
        }
    }
}

/// Coalesces identical consecutive rows into (x, y, rw, rh) RLE rectangles.
/// Returns Ok(count) (0 if empty), or Err(()) if max_runs exceeded.
pub fn mask_to_runs(
    w: usize,
    h: usize,
    mask: &[u8],
    stride: usize,
    threshold: u8,
    max_runs: usize,
    out_xywh: &mut [i32],
    stop: &dyn Fn() -> bool,
) -> Result<usize, ()> {
    if w == 0 || h == 0 {
        return Ok(0);
    }
    let row_eq = |y1: usize, y2: usize| -> bool {
        let r1 = &mask[y1 * stride..y1 * stride + w];
        let r2 = &mask[y2 * stride..y2 * stride + w];
        for x in 0..w {
            if (r1[x] >= threshold) != (r2[x] >= threshold) {
                return false;
            }
        }
        true
    };
    let mut count = 0usize;
    let mut top = 0usize;
    for y in 1..=h {
        if (y & 63) == 0 && stop() {
            return Ok(0);
        }
        if y < h && row_eq(top, y) {
            continue;
        }
        let row = &mask[top * stride..top * stride + w];
        let mut x = 0usize;
        while x < w {
            while x < w && row[x] < threshold {
                x += 1;
            }
            if x >= w {
                break;
            }
            let left = x;
            while x < w && row[x] >= threshold {
                x += 1;
            }
            if count >= max_runs {
                return Err(());
            }
            let off = count * 4;
            out_xywh[off] = left as i32;
            out_xywh[off + 1] = top as i32;
            out_xywh[off + 2] = (x - left) as i32;
            out_xywh[off + 3] = (y - top) as i32;
            count += 1;
        }
        top = y;
    }
    Ok(count)
}
