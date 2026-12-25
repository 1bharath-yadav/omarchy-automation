#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float progress;
    float bandWidth;
    float baseAlpha;
    vec4 shimmerColor;
    vec4 accentColor;
};

layout(binding = 1) uniform sampler2D source;

void main() {
    vec4 src = texture(source, qt_TexCoord0);
    if (src.a <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }

    float pos = qt_TexCoord0.x - qt_TexCoord0.y * 0.12;
    float band = 1.0 - smoothstep(0.0, bandWidth, abs(pos - progress));

    // Premultiplied alpha: text stays bright; a subtle dim shimmer band sweeps across it.
    float shade = mix(1.0, baseAlpha, band);
    fragColor = vec4(src.rgb * shade, src.a * shade) * qt_Opacity;
}
