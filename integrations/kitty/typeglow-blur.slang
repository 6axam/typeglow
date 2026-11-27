#language slang 2026
import kitty_custom_shader_types;
float energy(float4 sample) { return pow(saturate(sample.g), 0.45f) * sample.b; }
public float4 fragment_main(float4 color, KittyTextures t, KittyCustomShaderData d) {
    float wide = 0.f;
    float tight = 0.f;
    float wideWeight = 0.f;
    float tightWeight = 0.f;
    float2 pixel = 1.f / float2(d.viewport_size_pixels);
    [ForceUnroll]
    for (int i = -4; i <= 4; i++) {
        float e = energy(t.persist.Sample(t.pos + float2(float(i) * pixel.x, 0.f)));
        // Normalized convolution preserves stroke contrast on tiny dense fonts.
        // A max filter dilates all nearby strokes into one solid rectangle.
        float w = exp(-float(i * i) / 2.8f);
        float s = exp(-float(i * i) / 0.70f);
        wide += w * e;
        tight += s * e;
        wideWeight += w;
        tightWeight += s;
    }
    return float4(wide / wideWeight, tight / tightWeight, 0.f, 1.f);
}
