VARYING vec4 cartonColor;
VARYING float cartonSku;
void MAIN() {
    vec3 pigment = cartonColor.rgb;
    if (textured) {
        vec3 paper = texture(paperMap, UV0).rgb;
        // Texture pixels are sRGB; Qt's lit material expects linear color.
        paper = mix(paper / 12.92, pow((paper + 0.055) / 1.055, vec3(2.4)),
                    step(vec3(0.04045), paper));
        pigment *= paper;
    }
    if (focusedSku >= 0 && abs(cartonSku - float(focusedSku)) > 0.5) {
        float luminance = dot(pigment, vec3(0.2126, 0.7152, 0.0722));
        pigment = mix(pigment, vec3(luminance), 0.78);
        pigment = mix(pigment, vec3(0.68, 0.70, 0.73), 0.38);
    }
    BASE_COLOR = vec4(pigment, 1.0);
    ROUGHNESS = surfaceRoughness;
    SPECULAR_AMOUNT = surfaceSpecular;
    METALNESS = 0.0;
}
