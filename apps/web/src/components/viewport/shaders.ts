/** GLSL for CAD faces/edges and FE skin. Lights are defined in view space (headlight rig). */

export const LIGHTING = /* glsl */ `
  vec3 shade(vec3 n, vec3 v, vec3 albedo, float metal) {
    vec3 key = normalize(vec3(-0.45, 0.6, 0.75));
    vec3 fill = normalize(vec3(0.7, 0.2, 0.5));
    vec3 rim = normalize(vec3(0.1, -0.4, -1.0));
    float ndk = max(dot(n, key), 0.0);
    float ndf = max(dot(n, fill), 0.0);
    float hemi = 0.5 + 0.5 * n.y;
    vec3 h = normalize(key + v);
    float spec = pow(max(dot(n, h), 0.0), mix(24.0, 90.0, metal)) * mix(0.18, 0.5, metal);
    float fres = pow(1.0 - max(dot(n, v), 0.0), 3.0);
    vec3 col = albedo * (0.22 + 0.16 * hemi) + albedo * (0.62 * ndk + 0.22 * ndf);
    col += spec * vec3(1.0);
    col += fres * 0.10 * vec3(0.7, 0.85, 1.0);
    col += max(dot(n, rim), 0.0) * 0.06 * albedo;
    return col;
  }
`

export const CAD_VERT = /* glsl */ `
  attribute float faceId;
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vFaceId;
  varying vec3 vWorld;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vView = -mv.xyz;
    vFaceId = faceId;
    vWorld = (modelMatrix * vec4(position, 1.0)).xyz;
    gl_Position = projectionMatrix * mv;
  }
`

export const CAD_FRAG = /* glsl */ `
  precision highp float;
  uniform sampler2D stateTex;
  uniform int stateW;
  uniform vec3 baseColor;
  uniform vec3 hoverColor;
  uniform vec3 selectColor;
  uniform vec3 tintColor;
  uniform float opacity;
  uniform vec4 clipPlane;
  uniform float clipEnabled;
  // per-face display style: rgb colour (linear), a = opacity (0 = no style)
  uniform sampler2D styleTex;
  // 0 draws every face; 1 only opaque faces (depth write on); 2 only see-through faces (depth write off)
  uniform int drawPass;
  varying vec3 vNormal;
  varying vec3 vView;
  varying float vFaceId;
  varying vec3 vWorld;
  ${LIGHTING}
  void main() {
    if (clipEnabled > 0.5 && dot(vWorld, clipPlane.xyz) + clipPlane.w > 0.0) discard;
    int id = int(vFaceId + 0.5);
    ivec2 tc = ivec2(id % stateW, id / stateW);
    float st = texelFetch(stateTex, tc, 0).r * 255.0;
    int state = int(st + 0.5);
    if (state == 4) discard;
    vec3 n = normalize(vNormal);
    vec3 v = normalize(vView);
    if (!gl_FrontFacing) n = -n;
    vec4 sty = texelFetch(styleTex, tc, 0);
    vec3 albedo = sty.a > 0.0 ? sty.rgb : baseColor;
    float metal = 0.35;
    if (state == 3) albedo = mix(albedo, tintColor, 0.55);
    if (state == 2) albedo = selectColor;
    if (state == 1) albedo = hoverColor;
    if (state == 5) albedo = mix(selectColor, hoverColor, 0.5);
    vec3 col = shade(n, v, albedo, metal);
    float a = opacity * (sty.a > 0.0 ? sty.a : 1.0);
    if (state == 1 || state == 2 || state == 5) a = max(a, 0.92);
    bool seeThrough = a < 0.995;
    if (drawPass == 1 && seeThrough) discard;
    if (drawPass == 2 && !seeThrough) discard;
    gl_FragColor = vec4(col, a);
    #include <colorspace_fragment>
  }
`

export const EDGE_VERT = /* glsl */ `
  attribute float edgeId;
  varying float vEdgeId;
  varying vec3 vWorld;
  void main() {
    vEdgeId = edgeId;
    vWorld = (modelMatrix * vec4(position, 1.0)).xyz;
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    gl_Position = projectionMatrix * mv;
  }
`

export const EDGE_FRAG = /* glsl */ `
  precision highp float;
  uniform sampler2D stateTex;
  uniform int stateW;
  uniform vec3 baseColor;
  uniform vec3 hoverColor;
  uniform vec3 selectColor;
  uniform vec3 tintColor;
  uniform float opacity;
  uniform vec4 clipPlane;
  uniform float clipEnabled;
  varying float vEdgeId;
  varying vec3 vWorld;
  void main() {
    if (clipEnabled > 0.5 && dot(vWorld, clipPlane.xyz) + clipPlane.w > 0.0) discard;
    int id = int(vEdgeId + 0.5);
    ivec2 tc = ivec2(id % stateW, id / stateW);
    int state = int(texelFetch(stateTex, tc, 0).r * 255.0 + 0.5);
    if (state == 4) discard;
    vec3 col = baseColor;
    float a = opacity;
    if (state == 3) { col = tintColor; a = 1.0; }
    if (state == 2) { col = selectColor; a = 1.0; }
    if (state == 1 || state == 5) { col = hoverColor; a = 1.0; }
    gl_FragColor = vec4(col, a);
    #include <colorspace_fragment>
  }
`

export const SKIN_VERT = /* glsl */ `
  attribute vec3 bary;
  attribute float quality;
  varying vec3 vBary;
  varying float vQuality;
  varying vec3 vView;
  varying vec3 vWorld;
  void main() {
    vBary = bary;
    vQuality = quality;
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vView = -mv.xyz;
    vWorld = (modelMatrix * vec4(position, 1.0)).xyz;
    gl_Position = projectionMatrix * mv;
  }
`

export const SKIN_FRAG = /* glsl */ `
  precision highp float;
  uniform vec3 baseColor;
  uniform vec3 edgeColor;
  uniform float showEdges;
  uniform float wireOnly;
  uniform float useQuality;
  uniform sampler2D lut;
  uniform float qMin;
  uniform float qMax;
  uniform float qFlip;
  uniform float opacity;
  uniform vec4 clipPlane;
  uniform float clipEnabled;
  varying vec3 vBary;
  varying float vQuality;
  varying vec3 vView;
  varying vec3 vWorld;
  ${LIGHTING}
  void main() {
    if (clipEnabled > 0.5 && dot(vWorld, clipPlane.xyz) + clipPlane.w > 0.0) discard;
    vec3 n = normalize(cross(dFdx(vWorld), dFdy(vWorld)));
    // derivative normals are in world space; convert to view space for the headlight rig
    n = normalize((viewMatrix * vec4(n, 0.0)).xyz);
    vec3 v = normalize(vView);
    if (dot(n, v) < 0.0) n = -n;
    vec3 albedo = baseColor;
    // an element whose metric is undefined (NaN in q_*, e.g. Jacobian of a straight tet next to layer wedges) keeps the base colour
    if (useQuality > 0.5 && !isnan(vQuality)) {
      float t = clamp((vQuality - qMin) / max(qMax - qMin, 1e-9), 0.0, 1.0);
      if (qFlip > 0.5) t = 1.0 - t;
      albedo = texture(lut, vec2(t, 0.5)).rgb;
    }
    vec3 col = shade(n, v, albedo, 0.15);
    if (showEdges > 0.5) {
      vec3 d = fwidth(vBary);
      // a hidden edge (the diagonal of a quad face) has a constant coordinate: its derivative is 0, and smoothstep
      // with equal edges is undefined (noise on some renderers), so the upper edge never reaches 0
      vec3 a3 = smoothstep(vec3(0.0), max(d * 1.1, vec3(1e-6)), vBary);
      float e = min(min(a3.x, a3.y), a3.z);
      // wireframe: element edges only, light on the dark background
      if (wireOnly > 0.5) { if (e > 0.6) discard; col = albedo; }
      else col = mix(edgeColor, col, clamp(e, 0.0, 1.0));
    }
    gl_FragColor = vec4(col, opacity);
    #include <colorspace_fragment>
  }
`
