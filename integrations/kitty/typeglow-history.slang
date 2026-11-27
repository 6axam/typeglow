#language slang 2026
import kitty_custom_shader_types;

static const float TYPEGLOW_DURATION = 0.9f;
static const bool TYPEGLOW_ENABLED = true;

float lum(float3 rgb) { return dot(rgb, float3(0.2126f, 0.7152f, 0.0722f)); }

public float4 fragment_main(float4 color, KittyTextures t, KittyCustomShaderData d) {
    if (!TYPEGLOW_ENABLED) return float4(0.f);
    // Drop both previous luminance and ages at the end of the animation.
    // The first fast echo after an idle interval may be used as a baseline.
    if (t.animation_progress > 0.99f) return float4(0.f);
    float2 px = t.pos * float2(d.viewport_size_pixels);
    float4 before = t.persist.Sample(t.pos);
    float4 meta = t.persist.Sample(float2(0.5f, 0.5f) / float2(d.viewport_size_pixels));
    float now = fmod(d.timestamp, 16.f);
    float gap = fmod(now - meta.r * 16.f + 16.f, 16.f);
    bool valid = meta.a > 0.9f && gap < 0.95f;
    bool resized = abs(meta.g - float(d.viewport_size_pixels.x) / 8192.f) > 0.003f
                || abs(meta.b - float(d.viewport_size_pixels.y) / 8192.f) > 0.003f;
    float4 geo = d.active_window_geometry;
    bool inside = all(t.pos >= geo.xy) && all(t.pos < geo.xy + geo.zw);
    float light = lum(color.rgb);
    float saturation = max(color.r, max(color.g, color.b)) - min(color.r, min(color.g, color.b));
    float white = smoothstep(0.16f, 0.65f, light) * (1.f - smoothstep(0.10f, 0.28f, saturation));
    float dt = max(0.f, min(1.f, d.timestamp - d.last_rendered_at));
    float life = max(0.f, before.g - dt / TYPEGLOW_DURATION);
    bool changed = abs(light - before.r) > 0.09f;
    // Large sampled changes are scrolling/reflow, not a handful of new letters.
    float discontinuity = meta.a < 0.5f ? 1.f : 0.f;
    if (valid && !resized && inside && discontinuity < 0.5f) {
        if (changed && white > 0.08f) life = 1.f;
        if (changed && white <= 0.08f) life = 0.f;
    } else life = 0.f;
    if (!inside || white < 0.02f || t.animation_progress > 0.99f) life = 0.f;

    // One reserved padding pixel carries geometry/time, not screen contents.
    if (px.x < 1.f && px.y < 1.f) {
        int changedSamples = 0;
        if (valid && !resized) {
            [ForceUnroll]
            for (int i = 0; i < 32; i++) {
                float2 uv = float2((float(i % 8) + 0.5f) / 8.f, (float(i / 8) + 0.5f) / 4.f);
                float oldLight = t.persist.Sample(uv).r;
                float newLight = lum(t.backbuffer.Sample(uv).rgb);
                if (abs(oldLight - newLight) > 0.13f) changedSamples++;
            }
        }
        return float4(now / 16.f, float(d.viewport_size_pixels.x) / 8192.f,
                      float(d.viewport_size_pixels.y) / 8192.f, changedSamples > 3 ? 0.25f : 1.f);
    }
    return float4(light, life, white, 1.f);
}
