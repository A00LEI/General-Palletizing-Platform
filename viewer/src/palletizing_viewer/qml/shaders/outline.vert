void MAIN() {
    // XYZ custom components identify the long axis; never stretch carton edges.
    VERTEX *= mix(vec3(lineWidth), vec3(1.0), INSTANCE_DATA.xyz);
    POSITION = INSTANCE_MODELVIEWPROJECTION_MATRIX * vec4(VERTEX, 1.0);
}
