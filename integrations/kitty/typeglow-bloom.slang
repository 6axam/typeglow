#language slang 2026
import kitty_custom_shader_types;
static const bool TYPEGLOW_ENABLED = true;
// Same display-space warm white as the Quickshell/Telegram effect (#fff0c9).
float to_srgb(float c) {
    c = saturate(c);
    return c <= 0.0031308f ? c * 12.92f : 1.055f * pow(c, 1.f/2.4f) - 0.055f;
}
float to_linear(float c) {
    return c <= 0.04045f ? c / 12.92f : pow((c+0.055f)/1.055f, 2.4f);
}

public float4 fragment_main(float4 color, KittyTextures t, KittyCustomShaderData d) {
    if (!TYPEGLOW_ENABLED) return color;
    float4 meta = t.persist.Sample(float2(0.5f, 0.5f) / float2(d.viewport_size_pixels));
    if (meta.a < 0.5f) return color;
    float2 pixel = 1.f / float2(d.viewport_size_pixels);
    float wide = 0.f;
    float tight = 0.f;
    float wideWeight = 0.f;
    float tightWeight = 0.f;
    [ForceUnroll]
    for (int i = -4; i <= 4; i++) {
        float4 sample = t.a.Sample(t.pos + float2(0.f, float(i) * pixel.y));
        float w = exp(-float(i * i) / 2.8f);
        float s = exp(-float(i * i) / 0.70f);
        wide += w * sample.r;
        tight += s * sample.g;
        wideWeight += w;
        tightWeight += s;
    }
    wide /= wideWeight;
    tight /= tightWeight;
    float3 display = float3(to_srgb(color.r),to_srgb(color.g),to_srgb(color.b));
    float3 warm = float3(1.f,240.f/255.f,201.f/255.f);
    float3 result = lerp(display,warm,saturate(wide*0.70f));
    result = lerp(result,float3(1.f,0.99f,0.95f),saturate(tight*0.90f));
    result = max(display,result);
    return float4(to_linear(result.r),to_linear(result.g),to_linear(result.b),color.a);
}
