from rest_framework import serializers


DIRECTORATES = {
    'Technical Services': [
        'Electrical', 'Water Supply', 'Sanitation and Sewerage',
        'Roads and Stormwater',
    ],
    'Environmental & Waste Management': [
        'Waste Management', 'Environmental Management & Compliance',
        'Parks, Cemeteries & Open Space Management', 'Other',
    ],
    'Community Services': [
        'Disaster and Emergency Management', 'Law Enforcement',
        'Traffic Management', 'Arts and Culture', 'Cemeteries',
        'Community Facilities', 'Libraries', 'Parks and Public Open Spaces',
        'Social and Community Development', 'Sports and Recreation',
    ],
    'Corporate Services': [
        'Youth Development and Training',
        'Human Resources',
    ],
    'Finance': ['Revenue Protection'],
    'Development Planning': [
        'Land Use',
        'Spatial Planning',
        'Local Economic Development',
        'Tourism',
        'Town Planning',
    ],
}


class ServiceRequestCreateSerializer(serializers.Serializer):
    subject = serializers.CharField(max_length=200)
    directorate = serializers.ChoiceField(choices=list(DIRECTORATES))
    department = serializers.CharField(max_length=150)
    description = serializers.CharField(max_length=4000)
    service_address = serializers.CharField(max_length=255)
    required_service_date = serializers.DateField(
        required=False,
        allow_null=True,
    )
    latitude = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=-90,
        max_value=90,
    )
    longitude = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=-180,
        max_value=180,
    )

    def validate_subject(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('A subject is required.')
        return value

    def validate_description(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError(
                'A request description is required.'
            )
        return value

    def validate(self, attrs):
        department = attrs['department'].strip()
        allowed = DIRECTORATES.get(attrs['directorate'], [])
        if department not in allowed:
            raise serializers.ValidationError({
                'department': (
                    'Choose a department from the selected directorate.'
                )
            })
        attrs['department'] = department
        attrs['service_address'] = attrs['service_address'].strip()
        if not attrs['service_address']:
            raise serializers.ValidationError({
                'service_address': 'Give the address or area for the service.'
            })
        return attrs


class ServiceRequestMessageSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=4000, trim_whitespace=True)

    def validate_message(self, value):
        if not value:
            raise serializers.ValidationError('A message is required.')
        return value
