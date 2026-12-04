from palletizing_algorithm.residual_space import space_fitting_blocks


def test_gap_and_transposed_strips():
    from palletizing_algorithm import PalletSpec, Order, Placement
    pallet = PalletSpec(1100,1300,1500)
    obstacle = Placement(1,1,"BASE",1,0,0,0,1100,840,100,0,1)
    order = Order("X",427,263,253,10)
    options = space_fitting_blocks(pallet,order,[obstacle],10,10)
    assert options
    for b,x,y,z in options:
        assert y >= 850-1e-7
        assert x+b.span_length <= 1100+1e-7 and y+b.span_width <= 1300+1e-7
    assert any(b.box_count == 4 and b.span_width == 427 for b,x,y,z in options)


def test_floor_regions_include_internal_channel_and_avoid_upper_obstacle():
    from palletizing_algorithm.residual_space import _floor_regions
    # The same two walls can be at any height: their XY projection stays blocked.
    regions = _floor_regions(1000, 1000, ((0,200,0,1000),(600,1000,0,1000)), 10)
    assert (210,0,380,1000) in regions
    assert regions == _floor_regions(1000,1000,((0,200,0,1000),(600,1000,0,1000)),10)
