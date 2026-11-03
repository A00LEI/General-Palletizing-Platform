void MAIN() {
    vec3 linear = outlineColor.rgb;
    vec3 srgb = mix(12.92 * linear, 1.055 * pow(linear, vec3(1.0 / 2.4)) - 0.055,
                    step(vec3(0.0031308), linear));
    FRAGCOLOR = vec4(srgb, 1.0);
}
