import numpy as np
from pickasso.etsam_worker import crop_bounds, normalized_frame, pass_orders


def test_constant_border_crop_and_normalization():
    source = np.zeros((7,30,40), np.float32)
    source[:,3:27,5:36] = np.random.default_rng(41).normal(size=(7,24,31))
    bounds = crop_bounds(source, 0, 6)
    assert bounds == [3,27,5,36]
    frame = normalized_frame(source, 3, bounds, 2, 98)
    assert frame.shape == (24,31)
    assert frame.dtype == np.float32 and frame.min() == 0 and frame.max() == 1
    np.testing.assert_array_equal(normalized_frame(np.ones((1,5,5)),0,[0,5,0,5]),np.zeros((5,5)))


def test_center_out_covers_every_selected_slice_without_exceeding_range():
    orders = pass_orders(2, 10, 6, 'center-out')
    assert orders[0][1] == [6,7,8,9,10]
    assert orders[1][1] == [6,5,4,3,2]
    assert set(orders[0][1] + orders[1][1]) == set(range(2,11))
    assert pass_orders(2,4,3,'backward')[0][1] == [4,3,2]
