#version 450
// Pixel shader of the PC renderer: the 4J renderer's pixel shaders, selected by index (ported
// from their XenosRecomp translations). Unported indices use the world shader (0).

layout(location = 0) in vec4 inTexCoord;   // xy: texture coordinates, z: fog factor
layout(location = 1) in vec4 inColour;

layout(set = 0, binding = 0, std140) uniform Constants {
    vec4 vs[229];
    vec4 ps[16];       // diffuse_colour c0, fog_colour c1, lod c2, lerp_colour c3, add_colour c4,
                       // texLayer_colour c5..c8, tex_size c9
    ivec4 mode;
    vec4 alphaRef;
};
layout(set = 0, binding = 1) uniform sampler2D diffuseTexture;

layout(location = 0) out vec4 outColour;

vec3 applyFog(vec3 c) { return mix(ps[1].rgb, c, inTexCoord.z); }

void main() {
    vec4 diffuse = ps[0], add = ps[4], texLayer = ps[5];
    vec4 c;
    switch (mode.y) {
    case 9: {   // UI image: premultiplied, no vertex colour
        vec4 t = texture(diffuseTexture, inTexCoord.xy);
        float a = t.a * diffuse.a + add.a;
        c = vec4((t.rgb * texLayer.rgb * diffuse.rgb + add.rgb) * a, a);
        break;
    }
    case 10: {  // UI text: texture alpha only, premultiplied
        float ta = texture(diffuseTexture, inTexCoord.xy).a;
        vec4 v = inColour * diffuse;
        v.a *= ta;
        c = vec4(v.rgb * v.a, v.a);
        break;
    }
    case 4:     // world, projected texture coordinates
    case 5: {   // world without the lerp colour
        vec2 uv = mode.y == 4 ? inTexCoord.xy / max(inTexCoord.w, 1e-6) : inTexCoord.xy;
        vec4 t = texture(diffuseTexture, uv);
        c.a = t.a * diffuse.a * inColour.a;
        c.rgb = applyFog(t.rgb * texLayer.rgb * diffuse.rgb * inColour.rgb);
        break;
    }
    default: {  // 0: world: texture tinted, lerped toward lerp_colour, times colour, fogged
        vec4 t = texture(diffuseTexture, inTexCoord.xy);
        vec3 base = t.rgb * texLayer.rgb;
        base = mix(base, ps[3].rgb, ps[3].a);
        vec4 v = inColour * diffuse;
        c = vec4(applyFog(v.rgb * base), v.a * t.a);
        break;
    }
    }
    if (mode.z != 0 && c.a <= alphaRef.x) discard;
    outColour = c;
}
