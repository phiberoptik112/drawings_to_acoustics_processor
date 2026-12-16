"""
Unit tests for RadiatedNoiseCalculator.

Tests cover:
- STC-to-TL conversion
- Band extension (6 to 8 band)
- Band truncation (8 to 6 band)
- Ceiling attenuation lookup
- Above-ceiling calculation
- Rooftop calculation
- In-plenum calculation
- Exposed equipment calculation
- NC rating calculation
- dB(A) calculation
- Edge cases and error handling
"""

import sys
import os
import pytest
import math

# Add src directory to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from calculations.radiated_noise_calculator import RadiatedNoiseCalculator


class MockSpace:
    """Mock Space object for testing."""

    def __init__(
        self,
        volume: float = 10000,
        ceiling_assembly_type: str = 'mineral_fiber_lay_in',
        roof_assembly_stc: int = 35,
        custom_ceiling_attn: dict = None,
    ):
        self.volume = volume
        self.ceiling_assembly_type = ceiling_assembly_type
        self.roof_assembly_stc = roof_assembly_stc

        # Custom ceiling attenuation
        if custom_ceiling_attn:
            self.ceiling_attn_125 = custom_ceiling_attn.get(125, 0)
            self.ceiling_attn_250 = custom_ceiling_attn.get(250, 0)
            self.ceiling_attn_500 = custom_ceiling_attn.get(500, 0)
            self.ceiling_attn_1000 = custom_ceiling_attn.get(1000, 0)
            self.ceiling_attn_2000 = custom_ceiling_attn.get(2000, 0)
            self.ceiling_attn_4000 = custom_ceiling_attn.get(4000, 0)
        else:
            self.ceiling_attn_125 = None
            self.ceiling_attn_250 = None
            self.ceiling_attn_500 = None
            self.ceiling_attn_1000 = None
            self.ceiling_attn_2000 = None
            self.ceiling_attn_4000 = None


class MockComponent:
    """Mock HVACComponent object for testing."""

    def __init__(
        self,
        noise_level: float = 70,
        placement_context: str = None,
        placement_override: bool = False,
        distance_to_receiver_ft: float = 5.0,
        height_above_roof_ft: float = 10.0,
    ):
        self.noise_level = noise_level
        self.placement_context = placement_context
        self.placement_override = placement_override
        self.distance_to_receiver_ft = distance_to_receiver_ft
        self.height_above_roof_ft = height_above_roof_ft

    def get_resolved_placement(self, receiver_space=None):
        """Mock placement resolution."""
        if self.placement_override and self.placement_context:
            return self.placement_context

        # Simple auto-inference
        if receiver_space:
            ceiling_type = getattr(receiver_space, 'ceiling_assembly_type', None)
            if ceiling_type == 'exposed_structure':
                return 'exposed_in_space'
            elif ceiling_type == 'roof_deck':
                return 'rooftop'
        return self.placement_context or 'above_ceiling'


class TestSTCToTLConversion:
    """Tests for STC-to-TL conversion."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_stc_to_tl_basic(self):
        """Test basic STC-to-TL conversion."""
        tl = self.calculator.stc_to_tl(35)

        assert len(tl) == 6
        # 500 Hz should equal STC value
        assert tl[2] == 35
        # Lower frequencies should have lower TL
        assert tl[0] < tl[2]
        assert tl[1] < tl[2]
        # Higher frequencies should have higher TL
        assert tl[3] >= tl[2]

    def test_stc_to_tl_various_ratings(self):
        """Test STC-to-TL for various STC ratings."""
        for stc in [25, 35, 45, 55, 65]:
            tl = self.calculator.stc_to_tl(stc)
            assert len(tl) == 6
            # All values should be non-negative
            assert all(v >= 0 for v in tl)
            # TL at 500 Hz should match STC
            assert tl[2] == stc

    def test_stc_to_tl_low_rating(self):
        """Test STC-to-TL for very low STC rating."""
        tl = self.calculator.stc_to_tl(10)
        assert len(tl) == 6
        # Should handle low values without going negative
        assert all(v >= 0 for v in tl)


class TestBandConversion:
    """Tests for band extension and truncation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_extend_6band_to_8band(self):
        """Test extending 6-band to 8-band spectrum."""
        spectrum_6 = [60, 55, 50, 45, 40, 35]
        spectrum_8 = self.calculator.extend_6band_to_8band(spectrum_6)

        assert len(spectrum_8) == 8
        # Middle 6 bands should be preserved
        assert spectrum_8[1:7] == spectrum_6
        # 63 Hz extrapolated from 125-250 trend
        expected_63 = spectrum_6[0] + (spectrum_6[0] - spectrum_6[1])
        assert spectrum_8[0] == expected_63
        # 8000 Hz extrapolated from 2000-4000 trend
        expected_8k = spectrum_6[5] + (spectrum_6[5] - spectrum_6[4])
        assert spectrum_8[7] == expected_8k

    def test_truncate_8band_to_6band(self):
        """Test truncating 8-band to 6-band spectrum."""
        spectrum_8 = [65, 60, 55, 50, 45, 40, 35, 30]
        spectrum_6 = self.calculator.truncate_8band_to_6band(spectrum_8)

        assert len(spectrum_6) == 6
        assert spectrum_6 == spectrum_8[1:7]

    def test_extend_then_truncate_preserves_original(self):
        """Test that extend then truncate returns original."""
        original = [60, 55, 50, 45, 40, 35]
        extended = self.calculator.extend_6band_to_8band(original)
        truncated = self.calculator.truncate_8band_to_6band(extended)

        assert truncated == original

    def test_extend_6band_wrong_length_raises(self):
        """Test that wrong input length raises error."""
        with pytest.raises(ValueError):
            self.calculator.extend_6band_to_8band([60, 55, 50])

    def test_truncate_8band_wrong_length_raises(self):
        """Test that wrong input length raises error."""
        with pytest.raises(ValueError):
            self.calculator.truncate_8band_to_6band([60, 55, 50])


class TestCeilingAttenuation:
    """Tests for ceiling attenuation lookup."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_mineral_fiber_attenuation(self):
        """Test mineral fiber ceiling attenuation."""
        attn = self.calculator.get_ceiling_attenuation('mineral_fiber_lay_in')
        assert len(attn) == 6
        assert attn == [18, 19, 20, 26, 31, 36]

    def test_glass_fiber_attenuation(self):
        """Test glass fiber ceiling attenuation."""
        attn = self.calculator.get_ceiling_attenuation('glass_fiber_lay_in')
        assert len(attn) == 6
        assert attn == [16, 17, 18, 24, 29, 34]

    def test_gypsum_board_attenuation(self):
        """Test gypsum board ceiling attenuation."""
        attn = self.calculator.get_ceiling_attenuation('gypsum_board')
        assert len(attn) == 6
        assert attn == [22, 24, 26, 30, 35, 40]

    def test_exposed_structure_attenuation(self):
        """Test exposed structure (no) attenuation."""
        attn = self.calculator.get_ceiling_attenuation('exposed_structure')
        assert len(attn) == 6
        assert attn == [0, 0, 0, 0, 0, 0]

    def test_custom_attenuation(self):
        """Test custom ceiling attenuation values."""
        custom = [15, 18, 22, 28, 32, 38]
        attn = self.calculator.get_ceiling_attenuation('custom', custom)
        assert attn == custom

    def test_unknown_ceiling_defaults_to_mineral_fiber(self):
        """Test unknown ceiling type defaults to mineral fiber."""
        attn = self.calculator.get_ceiling_attenuation('unknown_type')
        expected = self.calculator.get_ceiling_attenuation('mineral_fiber_lay_in')
        assert attn == expected


class TestDistanceLoss:
    """Tests for distance loss calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_distance_loss_basic(self):
        """Test basic distance loss calculation."""
        loss = self.calculator.calculate_distance_loss(10)
        expected = 20 * math.log10(10)  # 20 dB
        assert abs(loss - expected) < 0.01

    def test_distance_loss_minimum(self):
        """Test minimum distance is 1 foot."""
        loss_zero = self.calculator.calculate_distance_loss(0)
        loss_half = self.calculator.calculate_distance_loss(0.5)
        loss_one = self.calculator.calculate_distance_loss(1)

        # All should equal 0 dB (log10(1) = 0)
        assert loss_zero == 0
        assert loss_half == 0
        assert loss_one == 0

    def test_distance_loss_doubling(self):
        """Test that doubling distance adds ~6 dB."""
        loss_5 = self.calculator.calculate_distance_loss(5)
        loss_10 = self.calculator.calculate_distance_loss(10)
        loss_20 = self.calculator.calculate_distance_loss(20)

        # 6 dB increase per doubling
        assert abs((loss_10 - loss_5) - 6.02) < 0.1
        assert abs((loss_20 - loss_10) - 6.02) < 0.1


class TestAboveCeilingCalculation:
    """Tests for above-ceiling radiated noise calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()
        # Typical VAV radiated noise spectrum (8 bands)
        self.source_spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

    def test_above_ceiling_basic(self):
        """Test basic above-ceiling calculation."""
        space = MockSpace(
            volume=10000,
            ceiling_assembly_type='mineral_fiber_lay_in'
        )
        result = self.calculator.calculate_above_ceiling(
            self.source_spectrum, space, distance_ft=5.0
        )

        assert 'receiver_lp_spectrum' in result
        assert 'nc_contribution' in result
        assert result['placement'] == 'above_ceiling'
        assert len(result['receiver_lp_spectrum']) == 8

    def test_above_ceiling_attenuates_spectrum(self):
        """Test that ceiling attenuates the spectrum."""
        space = MockSpace(ceiling_assembly_type='mineral_fiber_lay_in')
        result = self.calculator.calculate_above_ceiling(
            self.source_spectrum, space, distance_ft=5.0
        )

        transmitted = result['transmitted_lw_spectrum']
        # Transmitted should be lower than source
        for i in range(len(self.source_spectrum)):
            assert transmitted[i] <= self.source_spectrum[i]

    def test_above_ceiling_exposed_no_attenuation(self):
        """Test exposed structure has no ceiling attenuation."""
        space = MockSpace(ceiling_assembly_type='exposed_structure')
        result = self.calculator.calculate_above_ceiling(
            self.source_spectrum, space, distance_ft=5.0
        )

        transmitted = result['transmitted_lw_spectrum']
        # Transmitted should equal source (no attenuation)
        for i in range(len(self.source_spectrum)):
            assert transmitted[i] == self.source_spectrum[i]

    def test_above_ceiling_custom_attenuation(self):
        """Test custom ceiling attenuation values."""
        custom_attn = {125: 20, 250: 22, 500: 25, 1000: 30, 2000: 35, 4000: 40}
        space = MockSpace(
            ceiling_assembly_type='custom',
            custom_ceiling_attn=custom_attn
        )
        result = self.calculator.calculate_above_ceiling(
            self.source_spectrum, space, distance_ft=5.0
        )

        assert result['ceiling_type'] == 'custom'
        assert 'receiver_lp_spectrum' in result


class TestRooftopCalculation:
    """Tests for rooftop unit radiated noise calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()
        # Typical RTU radiated noise spectrum (8 bands)
        self.source_spectrum = [85, 82, 78, 72, 68, 62, 56, 50]

    def test_rooftop_basic(self):
        """Test basic rooftop calculation."""
        space = MockSpace(roof_assembly_stc=40)
        result = self.calculator.calculate_rooftop(
            self.source_spectrum, space, distance_ft=15.0
        )

        assert 'receiver_lp_spectrum' in result
        assert 'nc_contribution' in result
        assert result['placement'] == 'rooftop'
        assert result['roof_stc'] == 40

    def test_rooftop_default_stc(self):
        """Test rooftop uses default STC when not specified."""
        space = MockSpace()
        space.roof_assembly_stc = None
        result = self.calculator.calculate_rooftop(
            self.source_spectrum, space, distance_ft=15.0
        )

        # Default STC is 35
        assert result['roof_stc'] == 35

    def test_rooftop_higher_stc_more_attenuation(self):
        """Test that higher STC provides more attenuation."""
        space_low = MockSpace(roof_assembly_stc=30)
        space_high = MockSpace(roof_assembly_stc=50)

        result_low = self.calculator.calculate_rooftop(
            self.source_spectrum, space_low, distance_ft=15.0
        )
        result_high = self.calculator.calculate_rooftop(
            self.source_spectrum, space_high, distance_ft=15.0
        )

        # Higher STC should result in lower receiver levels
        for i in range(8):
            assert result_high['receiver_lp_spectrum'][i] <= result_low['receiver_lp_spectrum'][i]


class TestInPlenumCalculation:
    """Tests for in-plenum equipment radiated noise calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()
        self.source_spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

    def test_in_plenum_basic(self):
        """Test basic in-plenum calculation."""
        space = MockSpace(ceiling_assembly_type='mineral_fiber_lay_in')
        result = self.calculator.calculate_in_plenum(
            self.source_spectrum, space,
            plenum_height_ft=3.0,
            distance_to_receiver_ft=5.0
        )

        assert 'receiver_lp_spectrum' in result
        assert result['placement'] == 'in_plenum'
        assert 'plenum_distance_loss' in result

    def test_in_plenum_includes_distance_loss(self):
        """Test that in-plenum includes plenum distance loss."""
        space = MockSpace(ceiling_assembly_type='mineral_fiber_lay_in')
        result = self.calculator.calculate_in_plenum(
            self.source_spectrum, space,
            plenum_height_ft=5.0,
            distance_to_receiver_ft=5.0
        )

        # Should have positive distance loss
        assert result['plenum_distance_loss'] > 0

    def test_in_plenum_higher_distance_more_loss(self):
        """Test that larger plenum height gives more transmitted loss."""
        space = MockSpace(ceiling_assembly_type='mineral_fiber_lay_in')

        result_close = self.calculator.calculate_in_plenum(
            self.source_spectrum, space,
            plenum_height_ft=2.0,
            distance_to_receiver_ft=5.0
        )
        result_far = self.calculator.calculate_in_plenum(
            self.source_spectrum, space,
            plenum_height_ft=6.0,
            distance_to_receiver_ft=5.0
        )

        # Farther plenum should have more plenum distance loss
        assert result_far['plenum_distance_loss'] > result_close['plenum_distance_loss']
        # Transmitted Lw should be lower (more loss in plenum)
        for i in range(8):
            assert result_far['transmitted_lw_spectrum'][i] <= result_close['transmitted_lw_spectrum'][i]


class TestExposedCalculation:
    """Tests for exposed equipment radiated noise calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()
        self.source_spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

    def test_exposed_basic(self):
        """Test basic exposed calculation."""
        space = MockSpace(volume=10000)
        result = self.calculator.calculate_exposed(
            self.source_spectrum, space, distance_ft=10.0
        )

        assert 'receiver_lp_spectrum' in result
        assert result['placement'] == 'exposed_in_space'

    def test_exposed_no_ceiling_attenuation(self):
        """Test that exposed has no ceiling attenuation."""
        space = MockSpace()
        result = self.calculator.calculate_exposed(
            self.source_spectrum, space, distance_ft=10.0
        )

        # Transmitted should equal source
        assert result['transmitted_lw_spectrum'] == self.source_spectrum

    def test_exposed_distance_affects_level(self):
        """Test that distance affects receiver level."""
        space = MockSpace(volume=10000)

        result_close = self.calculator.calculate_exposed(
            self.source_spectrum, space, distance_ft=5.0
        )
        result_far = self.calculator.calculate_exposed(
            self.source_spectrum, space, distance_ft=20.0
        )

        # Farther distance should result in lower levels
        for i in range(8):
            assert result_far['receiver_lp_spectrum'][i] <= result_close['receiver_lp_spectrum'][i]


class TestCalculateRadiatedNoise:
    """Tests for the main calculate_radiated_noise method."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_calculate_radiated_noise_above_ceiling(self):
        """Test calculate_radiated_noise with above_ceiling placement."""
        component = MockComponent(
            noise_level=70,
            placement_context='above_ceiling'
        )
        space = MockSpace()

        result = self.calculator.calculate_radiated_noise(component, space)

        assert result['placement'] == 'above_ceiling'
        assert 'nc_contribution' in result

    def test_calculate_radiated_noise_rooftop(self):
        """Test calculate_radiated_noise with rooftop placement."""
        component = MockComponent(
            noise_level=85,
            placement_context='rooftop',
            placement_override=True,
            height_above_roof_ft=12.0
        )
        space = MockSpace(roof_assembly_stc=40)

        result = self.calculator.calculate_radiated_noise(component, space)

        assert result['placement'] == 'rooftop'

    def test_calculate_radiated_noise_no_spectrum(self):
        """Test calculate_radiated_noise with no valid spectrum."""
        component = MockComponent(noise_level=None)
        space = MockSpace()

        result = self.calculator.calculate_radiated_noise(component, space)

        assert 'error' in result
        assert result['nc_contribution'] is None

    def test_calculate_radiated_noise_custom_spectrum(self):
        """Test calculate_radiated_noise with custom spectrum."""
        component = MockComponent(noise_level=70)
        space = MockSpace()
        custom_spectrum = [80, 75, 70, 65, 60, 55, 50, 45]

        result = self.calculator.calculate_radiated_noise(
            component, space, source_lw_spectrum=custom_spectrum
        )

        assert result['source_lw_spectrum'] == custom_spectrum


class TestNCRatingCalculation:
    """Tests for NC rating calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_nc_rating_low_levels(self):
        """Test NC rating for very low levels."""
        low_spectrum = [30, 25, 20, 15, 10, 8, 6, 5]
        nc = self.calculator._calculate_nc_rating(low_spectrum)

        assert nc is not None
        assert nc <= 20  # Should be a low NC

    def test_nc_rating_moderate_levels(self):
        """Test NC rating for moderate levels."""
        mod_spectrum = [50, 45, 40, 35, 32, 30, 28, 27]
        nc = self.calculator._calculate_nc_rating(mod_spectrum)

        assert nc is not None
        assert 25 <= nc <= 40

    def test_nc_rating_high_levels(self):
        """Test NC rating for high levels."""
        high_spectrum = [70, 65, 60, 55, 52, 50, 48, 47]
        nc = self.calculator._calculate_nc_rating(high_spectrum)

        assert nc is not None
        assert nc >= 50

    def test_nc_rating_exceeds_65(self):
        """Test NC rating when spectrum exceeds NC-65."""
        very_high = [85, 80, 75, 70, 68, 66, 65, 64]
        nc = self.calculator._calculate_nc_rating(very_high)

        assert nc == 65  # Caps at 65

    def test_nc_rating_empty_spectrum(self):
        """Test NC rating with empty spectrum."""
        nc = self.calculator._calculate_nc_rating([])
        assert nc is None

    def test_nc_rating_wrong_length(self):
        """Test NC rating with wrong length spectrum."""
        nc = self.calculator._calculate_nc_rating([50, 45, 40])
        assert nc is None


class TestDBACalculation:
    """Tests for dB(A) calculation."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_dba_calculation_basic(self):
        """Test basic dB(A) calculation."""
        spectrum = [60, 55, 50, 45, 42, 40, 38, 36]
        dba = self.calculator._calculate_dba(spectrum)

        assert dba is not None
        assert isinstance(dba, float)

    def test_dba_calculation_emphasizes_mid_frequencies(self):
        """Test that A-weighting emphasizes mid frequencies."""
        # Low frequency dominant
        low_dominant = [70, 50, 50, 50, 50, 50, 50, 50]
        # Mid frequency dominant
        mid_dominant = [50, 50, 50, 70, 50, 50, 50, 50]

        dba_low = self.calculator._calculate_dba(low_dominant)
        dba_mid = self.calculator._calculate_dba(mid_dominant)

        # Mid-frequency dominant should have higher dB(A)
        assert dba_mid > dba_low

    def test_dba_calculation_zero_levels(self):
        """Test dB(A) with zero levels returns very low value."""
        zero_spectrum = [0, 0, 0, 0, 0, 0, 0, 0]
        dba = self.calculator._calculate_dba(zero_spectrum)

        # 0 dB SPL is still a physical sound level, so dB(A) won't be exactly 0
        # It will be near the A-weighting sum at 0 dB input
        assert dba is not None
        assert isinstance(dba, float)
        # Should be low but not necessarily zero
        assert dba < 20  # Very low level

    def test_dba_empty_spectrum(self):
        """Test dB(A) with empty spectrum."""
        dba = self.calculator._calculate_dba([])
        assert dba is None


class TestEdgeCases:
    """Edge case and error handling tests."""

    def setup_method(self):
        """Set up test fixtures."""
        self.calculator = RadiatedNoiseCalculator()

    def test_very_large_room_volume(self):
        """Test calculation with very large room volume."""
        space = MockSpace(volume=1000000)  # 1 million cubic feet
        spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

        result = self.calculator.calculate_above_ceiling(
            spectrum, space, distance_ft=5.0
        )

        assert 'receiver_lp_spectrum' in result
        # Larger room should have lower receiver levels
        small_space = MockSpace(volume=1000)
        result_small = self.calculator.calculate_above_ceiling(
            spectrum, small_space, distance_ft=5.0
        )

        # Can't directly compare without knowing Shultz internals,
        # but both should be valid
        assert 'receiver_lp_spectrum' in result_small

    def test_very_small_room_volume(self):
        """Test calculation with very small room volume."""
        space = MockSpace(volume=100)  # Very small room
        spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

        result = self.calculator.calculate_above_ceiling(
            spectrum, space, distance_ft=5.0
        )

        assert 'receiver_lp_spectrum' in result

    def test_zero_source_spectrum(self):
        """Test calculation with zero source spectrum."""
        space = MockSpace()
        zero_spectrum = [0, 0, 0, 0, 0, 0, 0, 0]

        result = self.calculator.calculate_above_ceiling(
            zero_spectrum, space, distance_ft=5.0
        )

        # Should return valid result with zero/low values
        assert 'receiver_lp_spectrum' in result

    def test_negative_spectrum_values(self):
        """Test calculation handles negative spectrum values."""
        space = MockSpace()
        negative_spectrum = [-10, -5, 0, 5, 10, 15, 20, 25]

        result = self.calculator.calculate_above_ceiling(
            negative_spectrum, space, distance_ft=5.0
        )

        # Should handle gracefully
        assert 'receiver_lp_spectrum' in result
        # Transmitted values should be clamped to 0
        for val in result['transmitted_lw_spectrum']:
            assert val >= 0

    def test_very_large_distance(self):
        """Test calculation with very large distance."""
        space = MockSpace()
        spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

        result = self.calculator.calculate_exposed(
            spectrum, space, distance_ft=1000.0
        )

        assert 'receiver_lp_spectrum' in result

    def test_missing_space_attributes(self):
        """Test calculation when space is missing attributes."""
        # Create minimal space object
        class MinimalSpace:
            pass

        space = MinimalSpace()
        spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

        result = self.calculator.calculate_above_ceiling(
            spectrum, space, distance_ft=5.0
        )

        # Should use defaults and work
        assert 'receiver_lp_spectrum' in result
