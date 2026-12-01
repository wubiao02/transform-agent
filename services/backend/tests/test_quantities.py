import pytest

from app.modules.quality import numeric_difference, quantities


@pytest.mark.parametrize('source,target', [
    ('短按此键2次', 'Press this button twice.'),
    ('按1次', 'Press once.'),
    ('长按2秒', 'Hold for two seconds.'),
    ('2s以上', 'at least two seconds'),
    ('＜15m的距离', 'less than 15 meters'),
    ('四门电动车窗一键升降', 'four-door power windows with one-touch control'),
])
def test_common_quantity_expressions_have_the_same_meaning(source, target):
    assert quantities(source) == quantities(target)
    difference = numeric_difference(source, target)
    assert difference is None


@pytest.mark.parametrize('source,target', [
    ('2秒', '3 seconds'), ('2秒', '2 meters'), ('版权所有', 'Copyright 2024'),
    ('2秒', 'Hold the button.'), ('至少2秒', 'less than 2 seconds'),
    ('2秒后再等3米', '3 seconds and 2 meters'),
])
def test_numeric_additions_omissions_values_units_and_ranges_remain_review_records(source, target):
    difference = numeric_difference(source, target)
    assert difference and difference['type'] == '数字单位'
    assert '待复核' in difference['title']
    assert difference['source'] == source and difference['machine'] == target


def test_chinese_compound_number_is_not_misread_as_its_last_digit():
    assert quantities('十五秒') != quantities('five seconds')


@pytest.mark.parametrize('source,target', [
    ('1公里', '1,000 meters'), ('2.0秒', '2 seconds'), ('十五秒', 'fifteen seconds'),
    ('至少2秒', 'at least two seconds'), ('两\n次', 'twice'),
])
def test_equivalent_values_never_create_visible_records(source, target):
    assert numeric_difference(source, target) is None


@pytest.mark.parametrize('source,target', [('-2秒', '2 seconds'), ('2°C', '2°F')])
def test_sign_and_temperature_units_are_not_lost(source, target):
    assert numeric_difference(source, target) is not None


@pytest.mark.parametrize('source,target', [('2-3秒', '2 to 3 seconds'), ('不少于2秒', 'not less than 2 seconds')])
def test_ranges_and_negated_comparisons_are_normalized(source, target):
    assert numeric_difference(source, target) is None


@pytest.mark.parametrize('source,target', [('100km/h', '100km'), ('not less than 2 seconds', 'less than 2 seconds')])
def test_speed_unit_loss_and_reversed_lower_bound_are_detected(source, target):
    assert numeric_difference(source, target) is not None


@pytest.mark.parametrize('source,target', [
    ('0≤自车车速≤150km/h', 'Vehicle speed between 0 and 150 km/h.'),
    ('若车速＞150km/h或持续踩加速踏板时间超过15min',
     'If the speed exceeds 150 km/h or the pedal is held for more than 15 min'),
    ('制动距离在50m~100m的范围内', 'braking distance 50m to 100m'),
    ('车间时距设置有4个挡位', 'There are four time gap settings'),
    ('至少每月检查胎压一次', 'Check tire pressure at least once a month'),
    ('等待约30min以上', 'wait at least 30 minutes or more'),
    ('距离车辆5m以上距离时', 'exceed a distance of 5 m from the vehicle'),
    ('需放置在车辆后方150m以外的范围内', 'place it more than 150m behind the vehicle'),
    ('360全景影像', '360-degree Surround View'),
    ('45km/\nh', '45 km/h'),
    ('第一次向上拨动', 'the first upward pull'),
    ('4颗摄像头', 'four cameras'),
    ('发动机型号及出厂编号①标签', 'Engine model and serial number label'),
    ('166 | 熄火闭锁', 'Engine-off lock'),
    ('2个或2个以上备胎', 'two or more spare tires'),
    ('1.5m', '1,5 m'),
    ('1kg', '1 кг'),
    ('10000', '10 000'),
    ('- 30℃', '-30°C'),
    ('10L', '10 л'),
    ('5km', '5 كم'),
])
def test_range_word_count_and_layout_equivalents_are_not_review_records(source, target):
    assert numeric_difference(source, target) is None


@pytest.mark.parametrize('source,target', [
    ('车速限制为10s', 'speed limit 20s'),
    ('2个挡位', 'three settings'),
    ('1.5m', '1.6m'),
    ('7℃以上', '7℉以上'),
    ('方向盘转动360°', 'Turn the steering wheel 180°'),
])
def test_real_numeric_differences_survive_normalization(source, target):
    assert numeric_difference(source, target) is not None
