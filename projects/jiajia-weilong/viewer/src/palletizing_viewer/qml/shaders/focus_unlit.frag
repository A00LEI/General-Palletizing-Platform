VARYING vec4 cartonColor;
VARYING float cartonSku;
void MAIN() {
    vec3 pigment = cartonColor.rgb;
    if (focusedSku >= 0 && abs(cartonSku - float(focusedSku)) > 0.5) {
        float luminance = dot(pigment, vec3(0.2126, 0.7152, 0.0722));
        pigment = mix(pigment, vec3(luminance), 0.85);
        pigment = mix(pigment, vec3(0.58, 0.60, 0.63), 0.58);
    }
    // Unshaded fragments bypass the lit pipeline's linear-to-sRGB conversion.
    pigment = mix(12.92 * pigment, 1.055 * pow(pigment, vec3(1.0 / 2.4)) - 0.055,
                  step(vec3(0.0031308), pigment));
    FRAGCOLOR = vec4(pigment, 1.0);
}
