VARYING vec4 cartonColor;
VARYING float cartonSku;
void MAIN() {
    cartonColor = INSTANCE_COLOR;
    cartonSku = INSTANCE_DATA.w;
    POSITION = INSTANCE_MODELVIEWPROJECTION_MATRIX * vec4(VERTEX, 1.0);
}
