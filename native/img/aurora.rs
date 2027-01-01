//! Pure-Rust procedural light field renderer for audio covers (replaces NumPy in aurora.py).

use std::f32::consts::PI;

const TAU: f32 = PI * 2.0;

#[derive(Clone, Copy)]
pub struct AuroraParams {
    pub bg: [f32; 3],
    pub c1: [f32; 3],
    pub c2: [f32; 3],
    pub c3: [f32; 3],
    pub hi: [f32; 3],
    pub motif: i32,
    pub field_kind: i32,
    pub flip_x: bool,
    pub flip_y: bool,
    pub phase: f32,
    pub cx0: f32,
    pub cy0: f32,
    pub ox: f32,
    pub oy: f32,
    pub sr: f32,
    pub light_ang: f32,
    pub tilt: f32,
    pub folds: f32,
    pub ang: f32,
    pub freq: f32,
    pub bands: i32,
    pub arms: i32,
    pub twist: f32,
    pub blobs: [[f32; 4]; 4], // (bx, by, sx, sy)
}

#[inline]
fn bell(z: f32) -> f32 {
    (-z * z).exp()
}

#[inline]
fn mix3(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] {
    let k = t.clamp(0.0, 1.0);
    [
        a[0] + k * (b[0] - a[0]),
        a[1] + k * (b[1] - a[1]),
        a[2] + k * (b[2] - a[2]),
    ]
}

#[inline]
fn add_scaled(dst: &mut [f32; 3], src: [f32; 3], s: f32) {
    dst[0] += src[0] * s;
    dst[1] += src[1] * s;
    dst[2] += src[2] * s;
}

/// Renders an n×n RGB32 (BGRA little-endian) light field image into `out_bgra` (length >= n*n*4).
pub fn render_aurora_field(n: usize, p: &AuroraParams, out_bgra: &mut [u8]) {
    let inv_n = 1.0 / n as f32;
    let flip_sign = if p.flip_x { 1.0f32 } else { -1.0f32 };
    let (ca_ang, sa_ang) = (p.ang.cos(), p.ang.sin());
    let (c_phase, s_phase) = (p.phase.cos(), p.phase.sin());

    for yi in 0..n {
        let y = (yi as f32 + 0.5) * inv_n;
        let row = yi * n * 4;
        for xi in 0..n {
            let x = (xi as f32 + 0.5) * inv_n;
            let mut u = if p.flip_x { 1.0 - x } else { x };
            let mut v = if p.flip_y { 1.0 - y } else { y };

            if p.motif == 5 {
                let dx = x - p.ox;
                let dy = y - p.oy;
                let dist = (dx * dx + dy * dy + 1e-7).sqrt();
                if dist < p.sr {
                    let rn = (dist / p.sr).min(1.0);
                    let lens_k = 0.52 + 0.42 * rn * rn;
                    let tw = 0.55 * (1.0 - rn * rn) * flip_sign;
                    let (ct, st) = (tw.cos(), tw.sin());
                    let u_src = p.ox + (dx * ct - dy * st) * lens_k;
                    let v_src = p.oy + (dx * st + dy * ct) * lens_k;
                    u = if p.flip_x { 1.0 - u_src } else { u_src };
                    v = if p.flip_y { 1.0 - v_src } else { v_src };
                }
            }

            let mut sky = p.bg;
            add_scaled(&mut sky, p.c1, 0.28 * bell((u - p.cx0) / 0.62) * bell((v - p.cy0) / 0.62));

            if p.motif == 2 {
                let dx = x - p.ox;
                let dy = y - p.oy;
                let r = (dx * dx + dy * dy + 1e-6).sqrt();
                let theta = dx.atan2(-dy);
                let corona = 0.95 * bell((r - 0.23) / 0.095) + 0.48 * bell((r - 0.28) / 0.24);
                let lit = 0.5 + 0.5 * (theta - p.light_ang).cos();
                let asym = 0.36 + 0.64 * lit;
                add_scaled(&mut sky, p.c1, 0.45 * bell((r - 0.30) / 0.34));
                add_scaled(&mut sky, mix3(p.c2, p.hi, lit), corona * asym);
            } else if p.motif == 3 {
                let px = u + p.tilt * (v - 0.4);
                let curtain_y = 0.28 + 0.13 * (px * p.folds + p.phase).sin()
                    + 0.05 * (px * p.folds * 1.7 - p.phase).cos();
                let dy = y - curtain_y;
                let drape = bell(dy / if dy > 0.0 { 0.11 } else { 0.32 });
                let pleats = 0.55 + 0.45 * (px * (p.folds * 2.1) + 1.1 * (y * 3.4 + p.phase).sin()).sin();
                add_scaled(&mut sky, mix3(p.c1, p.c2, 0.5 + 0.5 * (px * 3.8 + p.phase).sin()), 0.85 * drape * pleats);
                add_scaled(&mut sky, mix3(p.c2, p.c3, bell((x - 0.5) / 0.52)), 0.55 * bell((y - 0.56) / 0.16));
            } else if p.field_kind == 0 {
                let rx = (u - 0.5) * ca_ang - (v - 0.5) * sa_ang + 0.5;
                let ry = (u - 0.5) * sa_ang + (v - 0.5) * ca_ang + 0.5;
                for j in 0..p.bands {
                    let jf = j as f32;
                    let t = rx + 0.08 * (ry * 4.2 + rx * 3.8 + p.phase).sin();
                    let h_line = 0.48
                        + 0.14 * (p.freq * t + p.phase + jf * 0.95).sin()
                        + (jf - (p.bands - 1) as f32 * 0.5) * 0.17;
                    let delta = ry - h_line;
                    let width = 0.12 + 0.05 * (4.4 * t + 1.9 * jf + p.phase).sin();
                    let rib = 0.62 * bell(delta / (width * 0.80))
                        + 0.38 * bell(delta / if delta > 0.0 { width * 0.38 } else { width * 2.1 });
                    let ca = if j == 0 { p.c1 } else { p.c2 };
                    let cb = if j % 2 == 0 { p.c3 } else { p.hi };
                    let ink = mix3(ca, cb, 0.5 + 0.5 * (t * 3.6 + p.phase + jf).cos());
                    add_scaled(&mut sky, ink, rib * (0.72 + 0.28 * (t * 4.6 - jf * 1.8).cos()));
                }
            } else if p.field_kind == 1 {
                let wx = u + 0.15 * (v * 4.2 + p.phase).sin() + 0.07 * (u * 5.2 - v * 3.1).cos();
                let wy = v + 0.15 * (u * 4.2 - p.phase).cos() + 0.07 * (v * 5.2 + u * 3.0).sin();
                let cols = [(p.c1, 0.68f32), (p.c2, 0.62), (p.c3, 0.52), (p.hi, 0.28)];
                for i in 0..4 {
                    let [bx, by, sx, sy] = p.blobs[i];
                    let (col, gain) = cols[i];
                    add_scaled(&mut sky, col, gain * bell((wx - bx) / sx) * bell((wy - by) / sy));
                }
                let diag = (wx - 0.5) * c_phase + (wy - 0.5) * s_phase;
                let dark = [p.bg[0] * 0.55, p.bg[1] * 0.55, p.bg[2] * 0.55];
                sky = mix3(sky, dark, 0.48 * bell((diag + 0.18) / 0.22));
            } else if p.field_kind == 2 {
                let px = u + p.tilt * (v - 0.5);
                let curtain_y = 0.36 + 0.16 * (px * p.folds + p.phase).sin()
                    + 0.06 * (px * p.folds * 1.8 - p.phase).cos();
                let dy = v - curtain_y;
                let drape = bell(dy / if dy > 0.0 { 0.11 } else { 0.42 });
                let pleats = 0.54 + 0.46 * (px * (p.folds * 2.0) + 1.2 * (v * 3.2 + p.phase).sin()).sin();
                add_scaled(&mut sky, mix3(p.c1, p.c2, 0.5 + 0.5 * (px * 3.8 + p.phase).sin()), 0.86 * drape * pleats);
                add_scaled(&mut sky, mix3(p.c3, p.hi, (1.0 - dy.abs() / 0.32).clamp(0.0, 1.0)), 0.42 * bell(dy / 0.075));
            } else {
                let dx = u - 0.5;
                let dy = v - 0.5;
                let r = (dx * dx + dy * dy + 1e-6).sqrt();
                let theta = dy.atan2(dx);
                let sp = 0.5 + 0.5 * (p.arms as f32 * theta + p.twist * r + p.phase).sin();
                let env = (1.0 - (-(r / 0.14).powi(2)).exp()) * bell((r - 0.34) / 0.42);
                add_scaled(&mut sky, mix3(p.c1, p.c3, 0.5 + 0.5 * (theta + r * 2.8 + p.phase).cos()), 0.82 * sp * sp * env);
                add_scaled(&mut sky, mix3(p.c2, p.hi, (1.0 - r * 1.2).clamp(0.0, 1.0)), 0.48 * sp.powf(4.5) * env);
            }

            if p.motif == 5 {
                let r_orb = ((x - p.ox).powi(2) + (y - p.oy).powi(2) + 1e-7).sqrt();
                add_scaled(&mut sky, p.c3, 0.32 * bell((r_orb - p.sr * 0.72) / (p.sr * 0.24)));
            }

            let rad2 = (x - 0.5).powi(2) + (y - 0.5).powi(2);
            let vignette = 1.0 - 0.34 * (rad2 * 1.85).clamp(0.0, 1.0);
            let mut rgb = [0u8; 3];
            for c in 0..3 {
                let s = sky[c].max(0.0) * vignette;
                let lin = (s / (1.0 + 1.22 * s)) * 0.84;
                let srgb = if lin <= 0.0031308 {
                    12.92 * lin
                } else {
                    1.055 * lin.max(0.0).powf(1.0 / 2.4) - 0.055
                };
                rgb[c] = (srgb * 255.0 + 0.5).clamp(0.0, 255.0) as u8;
            }
            let off = row + xi * 4;
            out_bgra[off] = rgb[2];
            out_bgra[off + 1] = rgb[1];
            out_bgra[off + 2] = rgb[0];
            out_bgra[off + 3] = 255;
        }
    }
    let _ = TAU;
}

/// Applies seamless coprime-tiled film grain in place on an RGB32 buffer.
pub fn apply_aurora_grain(side: usize, stride: usize, seed: u32, bgra: &mut [u8]) {
    let mut state = (seed as u64).wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut next_gauss = || -> i16 {
        // Box-Muller via SplitMix64 (fast, deterministic, no external RNG crate).
        let mut step = || -> f32 {
            state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^= z >> 31;
            (((z >> 40) as u32) as f32 + 0.5) / ((1u32 << 24) as f32)
        };
        let u1 = step().max(1e-6);
        let u2 = step();
        let g = (-2.0 * u1.ln()).sqrt() * (TAU * u2).cos();
        (g * 2.5) as i16
    };
    const AW: usize = 89;
    const AH: usize = 97;
    const BW: usize = 101;
    const BH: usize = 83;
    let mut ta = [0i16; AW * AH];
    let mut tb = [0i16; BW * BH];
    for v in &mut ta {
        *v = next_gauss();
    }
    for v in &mut tb {
        *v = next_gauss();
    }
    for y in 0..side {
        let ra = (y % AH) * AW;
        let rb = (y % BH) * BW;
        let row = y * stride;
        for x in 0..side {
            let g = ta[ra + (x % AW)] + tb[rb + (x % BW)];
            let p = row + x * 4;
            bgra[p] = (bgra[p] as i16 + g).clamp(0, 255) as u8;
            bgra[p + 1] = (bgra[p + 1] as i16 + g).clamp(0, 255) as u8;
            bgra[p + 2] = (bgra[p + 2] as i16 + g).clamp(0, 255) as u8;
        }
    }
}
