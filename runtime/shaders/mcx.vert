#version 450
// Vertex shader of the PC renderer, covering the 4J renderer's vertex shaders by mode (ported
// from their XenosRecomp translations). Constants are the game's own vertex shader constant
// registers, read from the Direct3D device's shadow copy: matrices are rows (D3D convention,
// row vector times matrix).

layout(location = 0) in vec3 inPosition;
layout(location = 1) in vec2 inTexCoord;
layout(location = 2) in vec4 inColour;     // RGBA
layout(location = 3) in vec4 inNormal;
layout(location = 4) in vec2 inLightmap;   // raw 16-bit lightmap coordinates

layout(set = 0, binding = 0, std140) uniform Constants {
    vec4 vs[229];       // c0..c228: matWV c0, matP c4, matWV2 c8, vecFog c12, lights c13-c17,
                        // matUV c19, vecUVT2 c23, matTexGen c24/c28, vecUVScale c32, vecX/Y/Z c33-35,
                        // bone matrices c37 (48 of them)
    vec4 ps[16];        // pixel shader constants c0..c15
    ivec4 mode;         // x: vertex mode, y: pixel shader, z: alpha test on, w: unused
    vec4 alphaRef;      // x: alpha test reference
};
layout(set = 0, binding = 2) uniform sampler2D lightmapTexture;   // the vertex texture (sampler 16)

layout(location = 0) out vec4 outTexCoord;    // xy: texture coordinates, z: fog factor (1 = no fog)
layout(location = 1) out vec4 outColour;

// vertex modes
const int MODE_WORLD = 0, MODE_WORLD_LIT = 1, MODE_WORLD_NO_WV = 2, MODE_WORLD_NO_WV_LIT = 3,
          MODE_POSITION_ONLY = 4, MODE_UI = 5, MODE_NINE_SLICE = 6, MODE_NINE_SLICE_UV = 7,
          MODE_SKINNED = 8, MODE_SKINNED_LIT = 9;

// vs05/vs06: nine-slice panels. Per axis, edges below b.y / above b.z are rescaled about
// b.x / b.w by 1/scale and stop at the panel's middle; the centre stays.
float nineSlice(float p, vec4 b, float scale) {
    float mid = (b.y + b.z) * 0.5;
    float inv = 1.0 / scale;
    if (p <= b.y) return min((p - b.x) * inv + b.x, mid);
    if (p >= b.z) return max((p - b.w) * inv + b.w, mid);
    return p;
}

vec4 rows(vec4 v, int c) { return v.x * vs[c] + v.y * vs[c + 1] + v.z * vs[c + 2] + v.w * vs[c + 3]; }

float fogFactor(vec3 viewPosition) {
    vec4 fog = vs[12];                       // x: end or density, y: start, z: mode
    if (fog.z == 1.0) {                      // linear on radial distance
        float d = length(viewPosition);
        return clamp((abs(fog.x) - d) / (abs(fog.x) - abs(fog.y)), 0.0, 1.0);
    }
    if (fog.z == 2.0) return clamp(exp(fog.x * viewPosition.z), 0.0, 1.0);
    if (fog.z == 3.0) { float t = fog.x * viewPosition.z; return clamp(exp(-t * t), 0.0, 1.0); }
    return 1.0;
}

void main() {
    int m = mode.x;
    if (m == MODE_UI) {
        // 2D: x, y through the world-view rows, translation snapped to whole pixels
        vec2 p = inPosition.x * vs[0].xy + inPosition.y * vs[1].xy + floor(vs[3].xy);
        vec2 zw = inPosition.x * vs[0].zw + inPosition.y * vs[1].zw + vs[3].zw;
        gl_Position = rows(vec4(p, zw), 4);
        outColour = inColour;
        outTexCoord = vec4(inTexCoord, 1.0, 1.0);
        return;
    }
    if (m == MODE_POSITION_ONLY || m == MODE_NINE_SLICE || m == MODE_NINE_SLICE_UV) {
        // vs04: texture coordinates from the position, scaled and offset by vecUVScale (c32).
        // vs05 (MODE_NINE_SLICE) stretches the position nine-slice style (vecX c33, vecY c34,
        // vecZ c35) and keeps texture coordinates from the original position; vs06
        // (MODE_NINE_SLICE_UV) takes them from the stretched one.
        vec2 p = inPosition.xy;
        if (m != MODE_POSITION_ONLY) p = vec2(nineSlice(p.x, vs[33], vs[35].x), nineSlice(p.y, vs[34], vs[35].y));
        vec2 uvSource = m == MODE_NINE_SLICE ? inPosition.xy : p;
        gl_Position = rows(rows(vec4(p, 0.0, 1.0), 0), 4);
        outColour = vec4(1.0);
        outTexCoord = vec4(uvSource * vs[32].xy + vs[32].zw, 1.0, 1.0);
        return;
    }
    bool noWV = m == MODE_WORLD_NO_WV || m == MODE_WORLD_NO_WV_LIT;
    bool skinned = m == MODE_SKINNED || m == MODE_SKINNED_LIT;
    // vs08/vs09: entity models keep all their parts in one display list; each vertex names the
    // bone matrix (world-view of its part) that takes the place of matWV
    int matrix = skinned ? 37 + 4 * int(inNormal.w * 127.0 + 0.5) : 0;
    vec4 world = rows(vec4(inPosition, 1.0), 8);              // matWV2
    vec4 view = noWV ? world : rows(world, matrix);           // matWV or the bone
    gl_Position = rows(view, 4);                              // matP

    // lightmap: raw coordinates / 256, clamped below by vecUVT2, wrapped
    vec2 lm = fract(max(inLightmap * (1.0 / 256.0), vs[23].xy));
    vec3 light = texture(lightmapTexture, lm).rgb;
    vec4 colour = vec4(inColour.rgb * light, inColour.a);
    if (m == MODE_WORLD_LIT || m == MODE_WORLD_NO_WV_LIT || m == MODE_SKINNED_LIT) {
        // two directional lights and ambient (vecLight0/1 c13/14, colours c15/16, ambient c17)
        vec4 worldNormal = rows(vec4(inNormal.xyz, 0.0), 8);
        vec3 n = normalize((noWV ? worldNormal : rows(worldNormal, matrix)).xyz);
        vec3 lit = vs[17].rgb + max(dot(n, vs[13].xyz), 0.0) * vs[15].rgb + max(dot(n, vs[14].xyz), 0.0) * vs[16].rgb;
        colour.rgb *= min(lit, vec3(1.0));
    }
    outColour = colour;
    vec2 uv = inTexCoord.x * vs[19].xy + inTexCoord.y * vs[20].xy + vs[22].xy;   // matUV rows 0, 1, 3
    outTexCoord = vec4(uv, fogFactor(view.xyz), 1.0);
}
