def _sample_result():
    from palletizing_algorithm import (
        GripperSpec,
        Order,
        PackingResult,
        PalletPlan,
        PalletSpec,
        Placement,
    )

    placements = []
    sequence = 0
    for layer in range(2):
        for row in range(3):
            for column in range(4):
                sequence += 1
                x = 50 + column * 300
                y = 70 + row * 260
                z = layer * 180
                top_x = x + 140
                top_y = y + 120
                top_z = z + 180
                placements.append(
                    Placement(
                        pallet_id=1,
                        sequence=sequence,
                        order_id="QT3D-A" if (row + column) % 2 == 0 else "QT3D-B",
                        box_index=sequence,
                        x=x,
                        y=y,
                        z=z,
                        length=280,
                        width=240,
                        height=180,
                        rotation_z_deg=0,
                        support_ratio=1.0,
                        load_path_support_ratio=1.0,
                        transition_pose_value=(
                            top_x + (-160 if column >= 2 else 160),
                            top_y + (-120 if row >= 1 else 120),
                            top_z + 216,
                            0,
                            0,
                            0,
                        ),
                    )
                )
    return PackingResult(
        pallet=PalletSpec(1300, 1100, 1500),
        orders=[
            Order("QT3D-A", 280, 240, 180, 12),
            Order("QT3D-B", 280, 240, 180, 12),
        ],
        pallets=[PalletPlan(1, placements)],
        gripper=GripperSpec(420, 300, 10, 50, 70),
    )
