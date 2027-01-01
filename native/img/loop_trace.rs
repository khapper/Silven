//! Closed-loop magnetic lasso DP band tracing and edge snapping (replaces cv2.Sobel/boxFilter).

/// Closed/multi-point strip DP tracing along `points` (`(x, y)` pairs).
/// Writes resulting `(x, y)` pairs to `out_xy` and returns the number of points.
pub fn trace_loop_dp(
    w: usize,
    h: usize,
    argb: &[u8],
    stride: usize,
    points: &[[f32; 2]],
    radius: i32,
    closed: bool,
    stop: &dyn Fn() -> bool,
) -> Option<Vec<[f32; 2]>> {
    if stop() || points.len() < if closed { 3 } else { 2 } || w < 2 || h < 2 {
        return Some(Vec::new());
    }
    let rad = radius.clamp(1, 32);
    let n_pts = points.len();
    let mut lengths = Vec::with_capacity(n_pts);
    lengths.push(0.0f32);
    let mut total = 0.0f32;
    for i in 1..n_pts {
        let dx = points[i][0] - points[i - 1][0];
        let dy = points[i][1] - points[i - 1][1];
        total += dx.hypot(dy);
        lengths.push(total);
    }
    if total < 2.0 {
        return Some(Vec::new());
    }
    let step_div = (rad as f32 / 5.0).max(1.0);
    let n_steps = ((total / step_div) as usize).clamp(3, 12_000);
    let step_len = total / (n_steps - 1) as f32;

    let mut line = Vec::with_capacity(n_steps);
    let mut seg = 0usize;
    for i in 0..n_steps {
        let s = if i + 1 == n_steps { total } else { i as f32 * step_len };
        while seg + 2 < n_pts && lengths[seg + 1] < s {
            seg += 1;
        }
        let span = (lengths[seg + 1] - lengths[seg]).max(1e-6);
        let t = ((s - lengths[seg]) / span).clamp(0.0, 1.0);
        let px = points[seg][0] + (points[seg + 1][0] - points[seg][0]) * t;
        let py = points[seg][1] + (points[seg + 1][1] - points[seg][1]) * t;
        line.push([px, py]);
    }

    let mut normal = vec![[0.0f32; 2]; n_steps];
    for i in 0..n_steps {
        let (tx, ty) = if i == 0 {
            (line[1][0] - line[0][0], line[1][1] - line[0][1])
        } else if i + 1 == n_steps {
            (line[i][0] - line[i - 1][0], line[i][1] - line[i - 1][1])
        } else {
            (0.5 * (line[i + 1][0] - line[i - 1][0]), 0.5 * (line[i + 1][1] - line[i - 1][1]))
        };
        let nx = -ty;
        let ny = tx;
        let ln = nx.hypot(ny).max(0.001);
        normal[i] = [nx / ln, ny / ln];
    }

    let k_width = (rad * 2 + 1) as usize;
    let max_x = (w - 1) as f32;
    let max_y = (h - 1) as f32;
    let mut grid = vec![[0.0f32; 2]; n_steps * k_width];
    let mut score = vec![0.0f32; n_steps * k_width];

    let sample_px = |x: i32, y: i32| -> [f32; 4] {
        let cx = x.clamp(0, w as i32 - 1) as usize;
        let cy = y.clamp(0, h as i32 - 1) as usize;
        let p = cy * stride + cx * 4;
        [argb[p] as f32, argb[p + 1] as f32, argb[p + 2] as f32, argb[p + 3] as f32]
    };

    let sobel_at = |x: i32, y: i32| -> ([f32; 4], [f32; 4], f32, usize) {
        let p00 = sample_px(x - 1, y - 1);
        let p10 = sample_px(x, y - 1);
        let p20 = sample_px(x + 1, y - 1);
        let p01 = sample_px(x - 1, y);
        let p21 = sample_px(x + 1, y);
        let p02 = sample_px(x - 1, y + 1);
        let p12 = sample_px(x, y + 1);
        let p22 = sample_px(x + 1, y + 1);
        let inv = 1.0f32 / 1020.0;
        let mut gx = [0.0f32; 4];
        let mut gy = [0.0f32; 4];
        let mut best_s = -1.0f32;
        let mut best_c = 0usize;
        for c in 0..4 {
            gx[c] = ((p20[c] - p00[c]) + 2.0 * (p21[c] - p01[c]) + (p22[c] - p02[c])) * inv;
            gy[c] = ((p02[c] - p00[c]) + 2.0 * (p12[c] - p10[c]) + (p22[c] - p20[c])) * inv;
            let s = (gx[c] * gx[c] + gy[c] * gy[c]).sqrt().min(1.0);
            if s > best_s {
                best_s = s;
                best_c = c;
            }
        }
        (gx, gy, best_s, best_c)
    };

    let batch = ((192.0 / step_len.max(1.0)) as usize).max(8);
    let mut start = 0usize;
    while start < n_steps {
        if stop() {
            return None;
        }
        let end = (start + batch).min(n_steps);
        let mut x0 = w as i32;
        let mut y0 = h as i32;
        let mut x1 = 0i32;
        let mut y1 = 0i32;
        for i in start..end {
            let [lx, ly] = line[i];
            let [nx, ny] = normal[i];
            for k in 0..k_width {
                let off = (k as i32 - rad) as f32;
                let gx = (lx + nx * off).clamp(0.0, max_x);
                let gy = (ly + ny * off).clamp(0.0, max_y);
                grid[i * k_width + k] = [gx, gy];
                let ix = gx as i32;
                let iy = gy as i32;
                x0 = x0.min(ix);
                y0 = y0.min(iy);
                x1 = x1.max(ix);
                y1 = y1.max(iy);
            }
        }
        let tx0 = (x0 - 3).max(0);
        let ty0 = (y0 - 3).max(0);
        let tx1 = (x1 + 4).min(w as i32);
        let ty1 = (y1 + 4).min(h as i32);
        let tw = (tx1 - tx0) as usize;
        let th = (ty1 - ty0) as usize;

        let mut field = vec![0.0f32; tw * th];
        let mut s_gx = vec![0.0f32; tw * th];
        let mut s_gy = vec![0.0f32; tw * th];
        let mut has_alpha = false;
        let mut alpha_buf = vec![255u8; tw * th];
        for ly in 0..th {
            let iy = ty0 + ly as i32;
            for lx in 0..tw {
                let ix = tx0 + lx as i32;
                let (gx, gy, best_s, best_c) = sobel_at(ix, iy);
                let idx = ly * tw + lx;
                field[idx] = best_s;
                s_gx[idx] = gx[best_c];
                s_gy[idx] = gy[best_c];
                let a = argb[iy as usize * stride + ix as usize * 4 + 3];
                alpha_buf[idx] = a;
                if a < 220 {
                    has_alpha = true;
                }
            }
        }

        // 5x5 boxFilter on field using separable horizontal + vertical passes.
        let mut tmp_f = vec![0.0f32; tw * th];
        let mut smooth_f = vec![0.0f32; tw * th];
        for ly in 0..th {
            let row = ly * tw;
            for lx in 0..tw {
                let mut sum = 0.0f32;
                for d in -2i32..=2 {
                    let sx = (lx as i32 + d).clamp(0, tw as i32 - 1) as usize;
                    sum += field[row + sx];
                }
                tmp_f[row + lx] = sum * 0.2;
            }
        }
        for ly in 0..th {
            for lx in 0..tw {
                let mut sum = 0.0f32;
                for d in -2i32..=2 {
                    let sy = (ly as i32 + d).clamp(0, th as i32 - 1) as usize;
                    sum += tmp_f[sy * tw + lx];
                }
                smooth_f[ly * tw + lx] = sum * 0.2;
            }
        }

        let (a_min, a_max) = if has_alpha {
            let mut mn = vec![255u8; tw * th];
            let mut mx = vec![0u8; tw * th];
            for ly in 0..th {
                let ylo = ly.saturating_sub(1);
                let yhi = (ly + 1).min(th - 1);
                for lx in 0..tw {
                    let xlo = lx.saturating_sub(1);
                    let xhi = (lx + 1).min(tw - 1);
                    let mut lo = 255u8;
                    let mut hi = 0u8;
                    for ny in ylo..=yhi {
                        for nx in xlo..=xhi {
                            let v = alpha_buf[ny * tw + nx];
                            lo = lo.min(v);
                            hi = hi.max(v);
                        }
                    }
                    mn[ly * tw + lx] = lo;
                    mx[ly * tw + lx] = hi;
                }
            }
            (mn, mx)
        } else {
            (Vec::new(), Vec::new())
        };

        let rad_norm = rad as f32 + 1.5;
        let pi_k = 4.0f32 / (3.0 * std::f32::consts::PI);
        for i in start..end {
            let [nx, ny] = normal[i];
            for k in 0..k_width {
                let gi = i * k_width + k;
                let gx_pos = grid[gi][0];
                let gy_pos = grid[gi][1];
                let lx = (gx_pos as i32 - tx0).clamp(0, tw as i32 - 1) as usize;
                let ly = (gy_pos as i32 - ty0).clamp(0, th as i32 - 1) as usize;
                let ti = ly * tw + lx;
                let sx = s_gx[ti];
                let sy = s_gy[ti];
                let dx = if sx.abs() >= 0.4142 * sy.abs() { sx.signum() as i32 } else { 0 };
                let dy = if sy.abs() >= 0.4142 * sx.abs() { sy.signum() as i32 } else { 0 };
                let mag = field[ti];
                let bx = (lx as i32 - dx).clamp(0, tw as i32 - 1) as usize;
                let by = (ly as i32 - dy).clamp(0, th as i32 - 1) as usize;
                let ax = (lx as i32 + dx).clamp(0, tw as i32 - 1) as usize;
                let ay = (ly as i32 + dy).clamp(0, th as i32 - 1) as usize;
                let before = field[by * tw + bx];
                let after = field[ay * tw + ax];
                let ridge = mag >= 0.1 && mag >= before && mag >= after;
                let denom = before - 2.0 * mag + after;
                let shift = if ridge && denom < -1e-6 {
                    (0.5 * (before - after) / denom).clamp(-0.5, 0.5)
                } else {
                    0.0
                };
                let align = (sx * nx + sy * ny).abs() / sx.hypot(sy).max(1e-6);
                let direction = if mag >= 0.05 {
                    align.clamp(0.0, 1.0).acos() * pi_k
                } else {
                    2.0 / 3.0
                };
                let good = ((mag - 0.1) / 0.1).clamp(0.0, 1.0) * (0.6 + 0.4 * mag);
                let sax = (lx as i32 - 4 * dx).clamp(0, tw as i32 - 1) as usize;
                let say = (ly as i32 - 4 * dy).clamp(0, th as i32 - 1) as usize;
                let sbx = (lx as i32 + 4 * dx).clamp(0, tw as i32 - 1) as usize;
                let sby = (ly as i32 + 4 * dy).clamp(0, th as i32 - 1) as usize;
                let one_side_flat = if smooth_f[say * tw + sax].min(smooth_f[sby * tw + sbx]) <= 0.08 && mag >= 0.1 {
                    1.0f32
                } else {
                    0.0f32
                };
                let (alpha_edge, empty_void) = if has_alpha {
                    let ae = if a_min[ti] < 48 && a_max[ti] > 80 { 1.0f32 } else { 0.0f32 };
                    let ev = if a_max[ti] < 24 { 1.0f32 } else { 0.0f32 };
                    (ae, ev)
                } else {
                    (0.0, 0.0)
                };
                let off_abs = (k as i32 - rad).abs() as f32;
                let ridge_f = if ridge { 1.0f32 } else { 0.0f32 };
                score[gi] = 0.43 * ridge_f + 0.43 * good + 0.32 * one_side_flat + 0.45 * alpha_edge
                    - 0.35 * empty_void - 0.14 * direction - 0.22 * off_abs / rad_norm;
                if ridge {
                    grid[gi] = [
                        (lx as i32 + tx0) as f32 + 0.5 + shift * dx as f32,
                        (ly as i32 + ty0) as f32 + 0.5 + shift * dy as f32,
                    ];
                }
            }
        }
        start = end;
    }

    // Dynamic programming along the strip keeps the route in pointer order.
    let max_jump = step_len.ceil().max(2.0) as i32;
    let mut parent = vec![0i16; n_steps * k_width];
    for i in 1..n_steps {
        if (i & 63) == 0 && stop() {
            return None;
        }
        let prev = (i - 1) * k_width;
        let curr = i * k_width;
        for k in 0..k_width {
            let mut best = f32::NEG_INFINITY;
            let mut best_p = k as i16;
            let lo = (k as i32 - max_jump).max(0) as usize;
            let hi = (k as i32 + max_jump).min(k_width as i32 - 1) as usize;
            for p in lo..=hi {
                let jump = (k as i32 - p as i32).abs() as f32;
                let c = score[prev + p] - jump * 0.16;
                if c > best {
                    best = c;
                    best_p = p as i16;
                }
            }
            parent[curr + k] = best_p;
            score[curr + k] += best;
        }
    }

    let last_row = (n_steps - 1) * k_width;
    let mut j = 0usize;
    let mut best_last = f32::NEG_INFINITY;
    for k in 0..k_width {
        if score[last_row + k] > best_last {
            best_last = score[last_row + k];
            j = k;
        }
    }
    let mut out = vec![[0.0f32; 2]; n_steps];
    for i in (0..n_steps).rev() {
        out[i] = grid[i * k_width + j];
        if i > 0 {
            j = parent[i * k_width + j] as usize;
        }
    }
    if !closed {
        out[0] = points[0];
        out[n_steps - 1] = points[n_pts - 1];
    }
    Some(out)
}

/// Attract a lasso sample point to the strongest nearby contrast edge.
pub fn snap_to_edge_rgba(
    w: usize,
    h: usize,
    rgba: &[u8],
    stride: usize,
    px: f64,
    py: f64,
    radius: i32,
) -> (f64, f64) {
    let x = px.floor() as i32;
    let y = py.floor() as i32;
    let rad = radius.max(1);
    let step = (rad / 7).max(1);
    let wi = w as i32;
    let hi = h as i32;

    let search = |cx: i32, cy: i32, span: i32, hop: i32| -> Option<(i32, i32)> {
        let mut best = None;
        let mut threshold = 22.0f64;
        let y0 = hop.max(cy - span);
        let y1 = (hi - hop).min(cy + span + 1);
        let x0 = hop.max(cx - span);
        let x1 = (wi - hop).min(cx + span + 1);
        let rad_f = rad as f64;
        let mut ny = y0;
        while ny < y1 {
            let mut nx = x0;
            while nx < x1 {
                let dist = ((nx - x) as f64).hypot((ny - y) as f64);
                if dist <= rad_f {
                    let l = (ny as usize) * stride + ((nx - hop) as usize) * 4;
                    let r = (ny as usize) * stride + ((nx + hop) as usize) * 4;
                    let t = ((ny - hop) as usize) * stride + (nx as usize) * 4;
                    let b = ((ny + hop) as usize) * stride + (nx as usize) * 4;
                    let mut contrast = 0i32;
                    for c in 0..4 {
                        contrast = contrast.max((rgba[l + c] as i32 - rgba[r + c] as i32).abs());
                        contrast = contrast.max((rgba[t + c] as i32 - rgba[b + c] as i32).abs());
                    }
                    let score = contrast as f64 / (1.0 + 2.0 * dist / rad_f);
                    if score > threshold {
                        best = Some((nx, ny));
                        threshold = score;
                    }
                }
                nx += hop;
            }
            ny += hop;
        }
        best
    };

    let Some(coarse) = search(x, y, rad, step) else {
        return (px, py);
    };
    let edge = if step > 1 {
        search(coarse.0, coarse.1, step * 2, 1)
    } else {
        Some(coarse)
    };
    match edge {
        Some((ex, ey)) => (ex as f64 + 0.5, ey as f64 + 0.5),
        None => (px, py),
    }
}
