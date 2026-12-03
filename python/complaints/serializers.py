from rest_framework import serializers


class ReportReplySerializer(serializers.Serializer):
    created_at = serializers.DateTimeField()
    body = serializers.CharField()
    from_staff = serializers.BooleanField()
    author_name = serializers.SerializerMethodField()

    def get_author_name(self, obj):
        if isinstance(obj, dict):
            return obj.get('author_name') or (
                'Staff' if obj.get('from_staff') else 'Councillor'
            )
        return 'Unknown'


class ComplaintCreateSerializer(serializers.Serializer):
    """Fields a councillor supplies when logging a complaint.

    ``ward_number`` and ``status`` are deliberately absent: both are stamped
    server-side so a ward cannot be forged and a complaint cannot be created
    pre-escalated.
    """
    title = serializers.CharField(max_length=200)
    description = serializers.CharField(max_length=2000)
    # `category` and `location_address` are both NOT NULL with no default in
    # Supabase, so both are required here.
    category = serializers.CharField(max_length=100)
    location_address = serializers.CharField(max_length=255)
    issue_type = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default='',
    )
    assigned_department = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default='',
    )
    # The CMS only uses these two values.
    priority = serializers.ChoiceField(
        choices=['normal', 'urgent'], required=False, default='normal',
    )
    # Evidence. Both are optional: the CMS holds them as NULL for complaints
    # logged without a photo or pin, so their absence is normal.
    photo = serializers.ImageField(required=False, allow_null=True)
    latitude = serializers.FloatField(
        required=False, allow_null=True, min_value=-90, max_value=90)
    longitude = serializers.FloatField(
        required=False, allow_null=True, min_value=-180, max_value=180)

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('A subject is required.')
        return value

    def validate_description(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('A description is required.')
        return value

    def validate_category(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Choose a category.')
        return value

    def validate_location_address(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError(
                'Give the street or stand number.')
        return value


class ComplaintEscalateSerializer(serializers.Serializer):
    """Optional note explaining why the complaint is being escalated."""
    reason = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default='',
    )


class ComplaintReplySerializer(serializers.Serializer):
    """A councillor's text reply to a complaint conversation."""
    body = serializers.CharField(max_length=2000, trim_whitespace=True)

    def validate_body(self, value):
        if not value:
            raise serializers.ValidationError('Reply text is required.')
        return value
